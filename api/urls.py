from django.urls import path
from .views import BuildStartView, BuildStatusView, DownloadBuildView

urlpatterns = [
    path('build/', BuildStartView.as_view(), name='build-start'),
    path('status/<int:pk>/', BuildStatusView.as_view(), name='build-status'),
    path('download/<int:pk>/', DownloadBuildView.as_view(), name='build-download'),
]
