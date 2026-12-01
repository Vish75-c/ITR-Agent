import subprocess
from pathlib import Path

from django.conf import settings
from django.contrib import messages
from django.http import FileResponse, Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from . import jobs
from .forms import AssesseeForm, JobForm
from .models import Assessee, Job


def index(request):
    jobs.startup()
    return render(request, 'downloader/index.html', {
        'assessees': Assessee.objects.all(),
        'recent_jobs': Job.objects.select_related('assessee')[:15],
        'job_form': JobForm(),
        'downloads_root': settings.DOWNLOADS_ROOT,
    })


def assessee_form(request, pk=None):
    jobs.startup()
    instance = get_object_or_404(Assessee, pk=pk) if pk else None
    if request.method == 'POST':
        form = AssesseeForm(request.POST, instance=instance)
        if form.is_valid():
            a = form.save()
            messages.success(request, f'Saved {a}.')
            return redirect('index')
    else:
        initial = {}
        if instance:
            initial = {'name': instance.name, 'pan': instance.pan, 'dob': instance.dob_display}
        form = AssesseeForm(initial=initial, instance=instance)
    return render(request, 'downloader/assessee_form.html', {'form': form, 'instance': instance})


@require_POST
def assessee_delete(request, pk):
    a = get_object_or_404(Assessee, pk=pk)
    a.delete()
    messages.success(request, f'Deleted {a}. Downloaded files were left in place.')
    return redirect('index')


@require_POST
def job_start(request, pk):
    jobs.startup()
    a = get_object_or_404(Assessee, pk=pk)
    form = JobForm(request.POST)
    if not form.is_valid():
        messages.error(request, 'Pick a format.')
        return redirect('index')
    job = Job.objects.create(assessee=a, documents=['AIS'], fmt=form.cleaned_data['fmt'],
                             make_zip=form.cleaned_data['make_zip'])
    jobs.enqueue(job)
    return redirect('job_detail', pk=job.pk)


def job_detail(request, pk):
    jobs.startup()
    job = get_object_or_404(Job.objects.select_related('assessee'), pk=pk)
    return render(request, 'downloader/job.html', {'job': job})


def job_status(request, pk):
    job = get_object_or_404(Job, pk=pk)
    return JsonResponse({
        'status': job.status,
        'status_label': job.get_status_display(),
        'finished': job.is_finished,
        'error': job.error,
        'log': job.log,
        'files': [{'name': Path(f).name, 'url': f'/jobs/{job.pk}/files/{i}/'}
                  for i, f in enumerate(job.files)],
        'queue_position': Job.objects.filter(status=Job.QUEUED, created_at__lt=job.created_at).count()
        if job.status == Job.QUEUED else None,
    })


def job_file(request, pk, index):
    job = get_object_or_404(Job, pk=pk)
    try:
        path = Path(job.files[index]).resolve()
    except IndexError:
        raise Http404
    root = settings.DOWNLOADS_ROOT.resolve()
    if root not in path.parents or not path.is_file():
        raise Http404
    return FileResponse(path.open('rb'), as_attachment=True, filename=path.name)


@require_POST
def job_open_folder(request, pk):
    job = get_object_or_404(Job.objects.select_related('assessee'), pk=pk)
    folder = Path(job.out_dir or jobs.assessee_folder(job.assessee))
    if folder.is_dir():
        subprocess.run(['open', str(folder)], check=False)
    return JsonResponse({'ok': folder.is_dir()})
