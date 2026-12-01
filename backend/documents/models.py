from django.db import models
from django.conf import settings

from .catalog import TEMPLATE_CHOICES


class CV(models.Model):
    """Stored CV / resume created by the user."""
    TEMPLATE_CHOICES = TEMPLATE_CHOICES
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='cvs')
    title = models.CharField(max_length=200, default='My CV')
    template = models.CharField(max_length=20, choices=TEMPLATE_CHOICES, default='classic')
    # Look & feel: {accent, font, density, section_order, hidden}. See catalog.resolve_design.
    design = models.JSONField(default=dict, blank=True)
    # Optional headshot as a small data URL (compressed client-side). Free Render has no
    # persistent disk, so it lives in the row; list endpoints never load it.
    photo = models.TextField(blank=True, default='')
    headline = models.CharField(max_length=200, blank=True, default='')  # e.g. "Junior Data Analyst"
    links = models.JSONField(default=list, blank=True)  # [{label, url}] e.g. LinkedIn, GitHub, portfolio
    # Contact
    full_name = models.CharField(max_length=200, blank=True)
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=50, blank=True)
    location = models.CharField(max_length=200, blank=True)
    summary = models.TextField(blank=True)
    # Legacy plain text (fallback when structured is empty)
    experience = models.TextField(blank=True)
    education = models.TextField(blank=True)
    skills = models.TextField(blank=True)
    # Structured sections (JSON arrays)
    experience_structured = models.JSONField(default=list, blank=True)  # [{role, company, location, start_date, end_date, current, bullets}]
    education_structured = models.JSONField(default=list, blank=True)   # [{degree, institution, location, start_date, end_date, honors}]
    skills_structured = models.JSONField(default=list, blank=True)     # [{category, items}]
    # Additional sections
    certifications = models.JSONField(default=list, blank=True)        # [{name, issuer, date, url}]
    projects = models.JSONField(default=list, blank=True)              # [{name, description, tech, url}]
    languages = models.JSONField(default=list, blank=True)               # [{language, proficiency}]
    awards = models.JSONField(default=list, blank=True)                # [{name, issuer, date, description}]
    references = models.JSONField(default=list, blank=True)            # [{name, title, company, email, phone}]
    # Share
    share_token = models.CharField(max_length=32, unique=True, null=True, blank=True)
    # File name of the user's own Word file when they chose to keep its design (blob in CVSourceFile).
    source_name = models.CharField(max_length=200, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-updated_at']
        verbose_name = 'CV'
        verbose_name_plural = 'CVs'


class CVSourceFile(models.Model):
    """
    The user's own .docx, kept so we can export edits in their design. Separate table so CV
    queries never load the blob. `snapshot` holds the CV fields as read from this file: export
    compares them with the CV's current fields and rewrites only the text that changed.
    """
    cv = models.OneToOneField(CV, on_delete=models.CASCADE, related_name='source_file')
    data = models.BinaryField()
    snapshot = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)


class CVRevision(models.Model):
    """Snapshot of a CV at a point in time."""
    cv = models.ForeignKey(CV, on_delete=models.CASCADE, related_name='revisions')
    snapshot = models.JSONField()  # all CV fields for revert
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name = 'CV Revision'
        verbose_name_plural = 'CV Revisions'


class Application(models.Model):
    """Job application tracking: company, role, status, linked CV/letter."""
    STATUS_CHOICES = [
        ('draft', 'Draft'),
        ('applied', 'Applied'),
        ('interview', 'Interview'),
        ('offer', 'Offer'),
        ('rejected', 'Rejected'),
        ('withdrawn', 'Withdrawn'),
    ]
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='applications')
    job_title = models.CharField(max_length=200)
    company = models.CharField(max_length=200, blank=True)
    job_url = models.URLField(blank=True)
    deadline = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='draft')
    cv = models.ForeignKey(CV, on_delete=models.SET_NULL, null=True, blank=True, related_name='applications')
    letter = models.ForeignKey('Letter', on_delete=models.SET_NULL, null=True, blank=True, related_name='applications')
    notes = models.TextField(blank=True)
    # The advert text (from Tailor to a job), reused to write the matching cover letter.
    job_description = models.TextField(blank=True, default='')
    # Last email sent for this job from CareerDocs. Gmail ids let us find the conversation later.
    email_sent_at = models.DateTimeField(null=True, blank=True)
    # careerdocs = our SMTP, gmail_api = connected Gmail, gmail_compose = user sent it in Gmail themselves
    email_sent_via = models.CharField(max_length=20, blank=True, default='')
    email_sent_from = models.EmailField(blank=True, default='')
    email_sent_to = models.EmailField(blank=True, default='')
    email_subject = models.CharField(max_length=300, blank=True, default='')
    gmail_message_id = models.CharField(max_length=64, blank=True, default='')
    gmail_thread_id = models.CharField(max_length=64, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-updated_at']
        verbose_name = 'Application'
        verbose_name_plural = 'Applications'


class Letter(models.Model):
    """Professional letters: cover, internship, job app, recommendation, resignation."""
    LETTER_TYPE_CHOICES = [
        ('cover', 'Cover Letter'),
        ('internship', 'Internship Application'),
        ('job_application', 'Job Application Letter'),
        ('recommendation', 'Recommendation Letter'),
        ('resignation', 'Resignation Letter'),
    ]
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='letters')
    letter_type = models.CharField(max_length=20, choices=LETTER_TYPE_CHOICES)
    # Same template ids as CVs so a letter can match its CV.
    template = models.CharField(max_length=20, choices=TEMPLATE_CHOICES, default='classic')
    design = models.JSONField(default=dict, blank=True)
    sender_location = models.CharField(max_length=200, blank=True, default='')
    sender_headline = models.CharField(max_length=200, blank=True, default='')
    title = models.CharField(max_length=200, default='')
    # Content
    recipient_name = models.CharField(max_length=200, blank=True)
    recipient_title = models.CharField(max_length=200, blank=True)
    company = models.CharField(max_length=200, blank=True)
    body = models.TextField(help_text='Main letter content')
    # Sender
    sender_name = models.CharField(max_length=200, blank=True)
    sender_email = models.EmailField(blank=True)
    sender_phone = models.CharField(max_length=50, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-updated_at']
        verbose_name = 'Letter'
        verbose_name_plural = 'Letters'


class LetterRevision(models.Model):
    """Snapshot of a Letter at a point in time."""
    letter = models.ForeignKey(Letter, on_delete=models.CASCADE, related_name='revisions')
    snapshot = models.JSONField(help_text='letter_type, title, recipient_*, company, body, sender_*')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name = 'Letter Revision'
        verbose_name_plural = 'Letter Revisions'


class GmailAccount(models.Model):
    """A Gmail address the user connected so emails go out from their own mailbox (gmail.send scope only)."""
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='gmail_accounts')
    email = models.EmailField()
    refresh_token = models.TextField(help_text='Encrypted with Fernet (see documents/gmail.py). Never returned by the API.')
    needs_reconnect = models.BooleanField(default=False)
    connected_at = models.DateTimeField(auto_now_add=True)
    last_used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['connected_at']
        constraints = [models.UniqueConstraint(fields=['user', 'email'], name='uniq_gmail_per_user')]

    def __str__(self):
        return f'{self.email} ({self.user_id})'
