from django.db import models

class Build(models.Model):
    STATUS_CHOICES = [
        ('pending', 'Pending'),
        ('building', 'Building'),
        ('completed', 'Completed'),
        ('failed', 'Failed'),
    ]

    url = models.URLField()
    app_name = models.CharField(max_length=255)
    build_id = models.CharField(max_length=255, blank=True, null=True) # GitHub Run ID
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending')
    created_at = models.DateTimeField(auto_now_add=True)
    download_url = models.URLField(blank=True, null=True)

    def __str__(self):
        return f"{self.app_name} - {self.status}"
