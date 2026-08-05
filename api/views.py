import os
import requests
import threading
import time
import zipfile
import io
from datetime import datetime, timezone, timedelta

from django.conf import settings
from django.http import FileResponse
from rest_framework import status, views
from rest_framework.response import Response
from dotenv import load_dotenv

from .models import Build
from .serializers import BuildSerializer

load_dotenv()
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN")
GITHUB_REPO = "abduvoitow/web-to-exe-builder"
WORKFLOW_ID = "build-exe.yml"


def trigger_github_action(build_id, target_url, app_name):
    try:
        build = Build.objects.get(id=build_id)
        build.status = 'building'
        build.save()

        if not GITHUB_TOKEN:
            print("ERROR: GITHUB_TOKEN is not set.")
            build.status = 'failed'
            build.save()
            return

        headers = {
            "Accept": "application/vnd.github.v3+json",
            "Authorization": f"token {GITHUB_TOKEN}"
        }

        data = {
            "ref": "main",
            "inputs": {
                "target_url": target_url,
                "app_name": app_name,
                "build_id": str(build.id)
            }
        }

        url = f"https://api.github.com/repos/{GITHUB_REPO}/actions/workflows/{WORKFLOW_ID}/dispatches"
        print(f"DEBUG: Triggering GitHub Action at {url}")
        
        # Retry logic for the POST request
        response = None
        for attempt in range(3):
            try:
                response = requests.post(url, headers=headers, json=data, timeout=10)
                break
            except Exception as e:
                print(f"DEBUG: Connection error on trigger (attempt {attempt+1}): {e}")
                time.sleep(2)
                
        if not response:
            print("ERROR: Failed to trigger GitHub Action after retries.")
            build.status = 'failed'
            build.save()
            return
        
        if response.status_code == 204:
            # Add a 5 minute buffer to account for clock differences between local PC and GitHub servers
            trigger_time = datetime.now(timezone.utc) - timedelta(minutes=5)
            print("DEBUG: GitHub Action triggered successfully.")
            poll_github_action(build_id, app_name, headers, trigger_time)
        else:
            print(f"DEBUG: GitHub Response Status: {response.status_code}")
            print(f"DEBUG: GitHub Response: {response.text}")
            build.status = 'failed'
            build.save()
            
    except Exception as e:
        print("Build Error:", str(e))
        try:
            build = Build.objects.get(id=build_id)
            build.status = 'failed'
            build.save()
        except:
            pass


def poll_github_action(build_id, app_name, headers, trigger_time):
    # Wait for the run to appear in the list
    time.sleep(10)
    
    run_id = None
    runs_list_url = f"https://api.github.com/repos/{GITHUB_REPO}/actions/runs?event=workflow_dispatch&per_page=5"
    
    for _ in range(10):
        try:
            res = requests.get(runs_list_url, headers=headers, timeout=10)
            if res.status_code == 200:
                runs = res.json().get('workflow_runs', [])
                for run in runs:
                    run_created = datetime.strptime(run['created_at'], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
                    if run_created >= trigger_time:
                        run_id = run['id']
                        print(f"DEBUG: Found run ID: {run_id}")
                        break
                if run_id:
                    break
        except Exception as e:
            print(f"DEBUG: Connection error finding run, retrying... ({e})")
        time.sleep(5)
        
    if not run_id:
        print("ERROR: Could not find GitHub Action run.")
        Build.objects.filter(id=build_id).update(status='failed')
        return
        
    # Poll until completed
    error_count = 0
    run_detail_url = f"https://api.github.com/repos/{GITHUB_REPO}/actions/runs/{run_id}"
    
    while True:
        try:
            res = requests.get(run_detail_url, headers=headers, timeout=10)
            if res.status_code == 200:
                run_status = res.json().get('status')
                run_conclusion = res.json().get('conclusion')
                
                print(f"DEBUG: Run status: {run_status}, Conclusion: {run_conclusion}")
                
                if run_status == 'completed':
                    if run_conclusion == 'success':
                        download_artifact(build_id, run_id, app_name, headers)
                    else:
                        print("ERROR: GitHub Action failed.")
                        Build.objects.filter(id=build_id).update(status='failed')
                    break
            else:
                print(f"ERROR: Failed to check run status (HTTP {res.status_code}).")
            
            # Reset error count on successful request
            error_count = 0
            
        except Exception as e:
            error_count += 1
            print(f"DEBUG: Connection error polling status, retrying... ({e})")
            if error_count > 10:
                print("ERROR: Too many connection errors. Aborting.")
                Build.objects.filter(id=build_id).update(status='failed')
                break
                
        time.sleep(15)


def download_artifact(build_id, run_id, app_name, headers):
    try:
        from requests.adapters import HTTPAdapter
        from urllib3.util.retry import Retry
        
        session = requests.Session()
        retry = Retry(connect=5, read=5, backoff_factor=1, status_forcelist=[500, 502, 503, 504])
        adapter = HTTPAdapter(max_retries=retry)
        session.mount('http://', adapter)
        session.mount('https://', adapter)

        artifacts_url = f"https://api.github.com/repos/{GITHUB_REPO}/actions/runs/{run_id}/artifacts"
        
        # Retry the artifact listing fetch
        res = None
        for attempt in range(5):
            try:
                res = session.get(artifacts_url, headers=headers, timeout=30)
                break
            except Exception as e:
                print(f"DEBUG: Connection error fetching artifacts list (attempt {attempt+1}): {e}")
                time.sleep(4)
                if attempt == 4:
                    raise e
        
        if res and res.status_code == 200:
            artifacts = res.json().get('artifacts', [])
            if not artifacts:
                print("ERROR: No artifacts found.")
                Build.objects.filter(id=build_id).update(status='failed')
                return
                
            artifact_id = artifacts[0]['id']
            download_url = f"https://api.github.com/repos/{GITHUB_REPO}/actions/artifacts/{artifact_id}/zip"
            
            print(f"DEBUG: Downloading artifact {artifact_id}...")
            # Try to download up to 5 times in case of connection drop
            for attempt in range(5):
                try:
                    dl_res = session.get(download_url, headers=headers, timeout=60)
                    if dl_res.status_code == 200:
                        base_dir = settings.BASE_DIR.parent
                        output_dir = os.path.join(base_dir, 'builder', 'builds')
                        os.makedirs(output_dir, exist_ok=True)
                        
                        # Unzip the artifact
                        with zipfile.ZipFile(io.BytesIO(dl_res.content)) as z:
                            # Find the .exe file
                            exe_filename = None
                            for name in z.namelist():
                                if name.endswith('.exe'):
                                    exe_filename = name
                                    break
                            
                            if exe_filename:
                                final_path = os.path.join(output_dir, f"{build_id}_{app_name}.exe")
                                with open(final_path, 'wb') as f:
                                    f.write(z.read(exe_filename))
                                    
                                print(f"DEBUG: EXE saved to {final_path}")
                                Build.objects.filter(id=build_id).update(
                                    status='completed',
                                    download_url=f"http://localhost:8000/api/download/{build_id}/"
                                )
                                return
                        break # Break loop if successful
                    else:
                        print(f"ERROR: Failed to download artifact: {dl_res.status_code}")
                except Exception as e:
                    print(f"DEBUG: Connection error while downloading (attempt {attempt+1}): {e}")
                    time.sleep(5)
        else:
            print(f"ERROR: Failed to fetch artifacts list: {res.status_code if res else 'Unknown'}")
            
    except Exception as e:
        print(f"ERROR: Error in download_artifact: {e}")
        
    Build.objects.filter(id=build_id).update(status='failed')


class BuildStartView(views.APIView):
    def post(self, request):
        url = request.data.get('url', '').strip()
        app_name = request.data.get('app_name', '').strip()

        if not url or not app_name:
            return Response(
                {"error": "URL and App Name are required"},
                status=status.HTTP_400_BAD_REQUEST
            )

        if not url.startswith(('http://', 'https://')):
            return Response(
                {"error": "URL must start with http:// or https://"},
                status=status.HTTP_400_BAD_REQUEST
            )

        build = Build.objects.create(url=url, app_name=app_name)
        
        thread = threading.Thread(
            target=trigger_github_action,
            args=(build.id, url, app_name),
            daemon=True
        )
        thread.start()

        return Response({
            "message": "GitHub Action build started",
            "build": BuildSerializer(build).data
        }, status=status.HTTP_201_CREATED)


class BuildStatusView(views.APIView):
    def get(self, request, pk):
        try:
            build = Build.objects.get(pk=pk)
            return Response(BuildSerializer(build).data)
        except Build.DoesNotExist:
            return Response({"error": "Build not found"}, status=status.HTTP_404_NOT_FOUND)


class DownloadBuildView(views.APIView):
    def get(self, request, pk):
        try:
            build = Build.objects.get(pk=pk)
            if build.status != 'completed':
                return Response(
                    {"error": "Build not completed yet"},
                    status=status.HTTP_400_BAD_REQUEST
                )

            base_dir = settings.BASE_DIR.parent
            output_dir = os.path.join(base_dir, 'builder', 'builds')
            exe_path = os.path.join(output_dir, f'{build.id}_{build.app_name}.exe')

            if os.path.exists(exe_path):
                response = FileResponse(
                    open(exe_path, 'rb'),
                    content_type='application/x-msdownload'
                )
                response['Content-Disposition'] = f'attachment; filename="{build.app_name}.exe"'
                return response
            else:
                return Response({"error": "File not found on disk"}, status=status.HTTP_404_NOT_FOUND)

        except Build.DoesNotExist:
            return Response({"error": "Build not found"}, status=status.HTTP_404_NOT_FOUND)
