import re

from django import forms

from . import dob as dobmod
from .models import Assessee, Job

PAN_RE = re.compile(r'^[A-Z]{5}[0-9]{4}[A-Z]$')


class AssesseeForm(forms.Form):
    name = forms.CharField(max_length=200, required=False,
                           widget=forms.TextInput(attrs={'placeholder': 'e.g. Ramesh Kumar / ABC Pvt Ltd'}))
    pan = forms.CharField(label='PAN', max_length=10,
                          widget=forms.TextInput(attrs={'placeholder': 'ABCDE1234F', 'autocapitalize': 'characters'}))
    password = forms.CharField(label='e-Filing portal password', required=False,
                               widget=forms.PasswordInput(render_value=False, attrs={'autocomplete': 'new-password'}))
    dob = forms.CharField(label='Date of birth (optional)', required=False,
                          help_text='Leave blank: it is read from the portal automatically when needed.',
                          widget=forms.TextInput(attrs={'placeholder': 'DD/MM/YYYY'}))

    def __init__(self, *args, instance: Assessee | None = None, **kwargs):
        self.instance = instance
        super().__init__(*args, **kwargs)
        if instance:
            self.fields['password'].help_text = 'Leave blank to keep the saved password.'
        else:
            self.fields['password'].required = True

    def clean_pan(self):
        pan = self.cleaned_data['pan'].strip().upper()
        if not PAN_RE.match(pan):
            raise forms.ValidationError('PAN must look like ABCDE1234F.')
        qs = Assessee.objects.filter(pan=pan)
        if self.instance:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise forms.ValidationError('An assessee with this PAN already exists.')
        return pan

    def clean_dob(self):
        raw = self.cleaned_data['dob'].strip()
        if not raw:
            return ''
        d = dobmod.normalize_date(raw)
        if not d:
            raise forms.ValidationError('Enter the date as DD/MM/YYYY.')
        return d

    def save(self) -> Assessee:
        a = self.instance or Assessee()
        cd = self.cleaned_data
        a.name, a.pan = cd['name'].strip(), cd['pan']
        if cd['password']:
            a.password = cd['password']
        if cd['dob'] != a.dob:
            a.dob, a.dob_source = cd['dob'], ('manual' if cd['dob'] else '')
        a.save()
        return a


class JobForm(forms.Form):
    fmt = forms.ChoiceField(choices=Job.FORMAT_CHOICES, widget=forms.RadioSelect, initial='JSON')
    make_zip = forms.BooleanField(required=False, label='Also put all years into one ZIP')
