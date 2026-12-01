from django.urls import path

from . import views

urlpatterns = [
    path('', views.index, name='index'),
    path('assessees/new/', views.assessee_form, name='assessee_new'),
    path('assessees/<int:pk>/edit/', views.assessee_form, name='assessee_edit'),
    path('assessees/<int:pk>/delete/', views.assessee_delete, name='assessee_delete'),
    path('assessees/<int:pk>/download/', views.job_start, name='job_start'),
    path('jobs/<int:pk>/', views.job_detail, name='job_detail'),
    path('jobs/<int:pk>/status/', views.job_status, name='job_status'),
    path('jobs/<int:pk>/files/<int:index>/', views.job_file, name='job_file'),
    path('jobs/<int:pk>/open-folder/', views.job_open_folder, name='job_open_folder'),
]
