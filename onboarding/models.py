from django.db import models
from django.utils import timezone
import uuid
from jobs.models import Job,JobApplication
from accounts.models import User
# class Job(models.Model):
#     DEPARTMENT_CHOICES = [('sales',"Sales"),("marketing","Marketing"),("hr","HR"),("finance","Finance"),("engineering","Engineering")]
#     JOB_CHOICES = [("full-time","Full-time"),("part-time","Part-time"),("intern","Intern"),("contract","Contract")]

#     id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
#     name = models.CharField(max_length=250)
#     company =models.ForeignKey(Company, on_delete=models.CASCADE, related_name='jobs')
#     is_active = models.BooleanField(default=True)
#     job_openings = models.IntegerField(blank=True,null=True)
#     application_link = models.URLField(blank=True,null=True)
#     location = models.CharField(max_length=50,blank=True,null=True)
#     department = models.CharField(choices=DEPARTMENT_CHOICES,blank=True)
#     job_type = models.CharField(choices=JOB_CHOICES,default="full-time")
#     description = models.TextField(max_length=300,blank=True,default="")
#     expirience = models.CharField(blank=True,null=True)
#     salary_min =models.PositiveIntegerField(blank=True,null=True)
#     salary_max = models.PositiveIntegerField(blank=True,null=True)
#     mrf = models.ForeignKey(MRF, on_delete=models.CASCADE, related_name='jobs')

# class Candidate(models.Model):
#     CHOICES = [

#     # Submission
#     ("received", "received"),

#     # Screening & Interview
#     ("shortlisted", "Shortlisted"),
#     ("interview_pending", "Interview Pending"),
#     ("interview_done", "Interview Completed"),
#     ("interview_rejected", "Rejected After Interview"),

#     # Approval Stage
#     ("selected", "Selected by Interview Panel"),
#     ("approval_pending", "Approval Pending (Sent to Hiring Manager)"),
#     ("approved", "Approved by Hiring Manager"),
#     ("approval_rejected", "Rejected During Approval"),

#     # SALARY DOCUMENT FLOW
#     ("salary_docs_pending", "Salary Documents Pending"),
#     ("salary_docs_uploaded", "Salary Documents Uploaded"),
#     ("hr_review_docs", "HR Reviewing Salary Documents"),
#     ("hr_review_ok", "HR Review Completed"),
#     ("hr_review_rejected", "HR Rejected Salary Documents"),

#     # SALARY ANNEXURE FLOW
#     ("salary_annexure_prep", "Salary Annexure Under Preparation"),
#     ("salary_annexure_sent", "Salary Annexure Sent to HR Head"),
#     ("approved_annexure", "Salary Annexure Approved"),
#     ("rejected_annexure", "Salary Annexure Rejected"),

#     # Offer Stage
#     ("offer_pending", "Offer Preparation Pending"),
#     ("offer_sent", "Offer Sent"),
#     ("offer_accepted", "Offer Accepted"),
#     ("offer_rejected", "Offer Rejected by Candidate"),

#     # RESIGNATION FLOW
#     ("resignation_pending", "Resignation Pending (Upload Required)"),
#     ("resignation_uploaded", "Resignation Uploaded"),
#     ("resignation_review", "Resignation Under Review"),
#     ("resignation_approved", "Resignation Approved"),
#     ("resignation_rejected", "Resignation Rejected"),

#     # JOINING DOCUMENT FLOW
#     ("docs_pending", "Joining Documents Pending"),
#     ("docs_uploaded", "Joining Documents Uploaded"),
#     ("review_docs", "Document Review In Progress"),
#     ("docs_approved", "Documents Approved"),
#     ("docs_incomplete", "Documents Incomplete"),
#     ("docs_unclear", "Documents Unclear"),

#     # JOINING FLOW
#     ("joining_pending", "Joining Pending"),
#     ("joining_poned", "Joining Postponed"),
#     ("joined", "Joined"),

#     # General Rejection (fallback)
#     ("rejected", "Rejected"),
# ]

#     id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
#     name = models.CharField(max_length=255)
#     email = models.EmailField(unique=True)
#     phone = models.CharField(max_length=20)
#     job =models.ForeignKey(Job, on_delete=models.CASCADE, related_name='candidates')
#     stage = models.CharField(max_length=50, choices=CHOICES, default="received")
#     is_active = models.BooleanField(default=True)
#     # designation = models.CharField(max_length=50,blank=True,null=True)
#     location = models.CharField(max_length=50,blank=True,null=True)
#     expirience = models.CharField(max_length=50,blank=True,null=True)
#     current_employer = models.CharField(max_length=50,blank=True,null=True)
#     relative_exp = models.CharField(max_length=50,blank=True,null=True)
#     match_score = models.IntegerField(blank=True,null=True)
#     current_ctc = models.IntegerField(blank=True,null=True)
#     expected_ctc = models.IntegerField(blank=True,null=True)
#     education = models.CharField(max_length=100,blank=True,null=True, default="")
#     availibility = models.CharField(blank=True,null=True)
#     notice_period = models.CharField(blank=True,null=True)
#     linkedin_link = models.URLField(blank=True,null=True)
#     portfolio_link = models.URLField(blank=True,null=True)
#     # attachments = JSONField(default=list, blank=True) # Stores file paths
#     joining_date = models.DateField(null=True, blank=True)
#     created_at = models.DateTimeField(default=timezone.now)
#     updated_at = models.DateTimeField(default=timezone.now)

def application_upload_path(instance, filename):
    return f"documents/{instance.job_application.id}/{filename}"

class JobApplicationDocument(models.Model):
    STATUS_CHOICES = [
        ("pending", "Pending"),
        ("uploaded", "Uploaded"),
        ("approved", "Approved"),
        ("unclear", "Unclear"),
        ("incomplete",'Incomplete'),
        ("rejected", "Rejected"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    job_application = models.OneToOneField(
        JobApplication,
        on_delete=models.CASCADE,
        related_name="documents"
    )

    # Salary
    salary_slip_1 = models.FileField(upload_to=application_upload_path, null=True, blank=True)
    salary_slip_1_approved = models.BooleanField(default=False)
    salary_slip_2 = models.FileField(upload_to=application_upload_path, null=True, blank=True)
    salary_slip_2_approved = models.BooleanField(default=False)
    salary_slip_3 = models.FileField(upload_to=application_upload_path, null=True, blank=True)
    salary_slip_3_approved = models.BooleanField(default=False)   
    bank_statement = models.FileField(upload_to=application_upload_path, null=True, blank=True)
    bank_statement_approved = models.BooleanField(default=False)
    # salary_status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="pending")
    # salary_remarks = models.TextField(blank=True, null=True)

    # Resignation
    resignation_letter = models.FileField(upload_to=application_upload_path, null=True, blank=True)
    resignation_letter_approved = models.BooleanField(default=False)
    resignation_acceptance = models.FileField(upload_to=application_upload_path, null=True, blank=True)
    resignation_acceptance_approved = models.BooleanField(default=False)
    # resignation_status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="pending")
    # resignation_remarks = models.TextField(blank=True, null=True)

    # Personal
    aadhaar = models.FileField(upload_to=application_upload_path, null=True, blank=True)
    aadhaar_approved = models.BooleanField(default=False)
    pan = models.FileField(upload_to=application_upload_path, null=True, blank=True)
    pan_approved = models.BooleanField(default=False)
    passport = models.FileField(upload_to=application_upload_path, null=True, blank=True)
    passport_approved = models.BooleanField(default=False)
    photograph = models.FileField(upload_to=application_upload_path, null=True, blank=True)
    photograph_approved = models.BooleanField(default=False)
    address_proof = models.FileField(upload_to=application_upload_path, null=True, blank=True)
    address_proof_approved = models.BooleanField(default=False)

    # Education
    tenth_certificate = models.FileField(upload_to=application_upload_path, null=True, blank=True)
    twelfth_certificate = models.FileField(upload_to=application_upload_path, null=True, blank=True)
    graduation_certificate = models.FileField(upload_to=application_upload_path, null=True, blank=True)
    post_graduation_certificate = models.FileField(upload_to=application_upload_path, null=True, blank=True)
    additional_certificate_1 = models.FileField(upload_to=application_upload_path, null=True, blank=True)
    additional_certificate_2 = models.FileField(upload_to=application_upload_path, null=True, blank=True)
    additional_certificate_3 = models.FileField(upload_to=application_upload_path, null=True, blank=True)
    tenth_certificate_approved = models.BooleanField(default=False)
    twelfth_certificate_approved = models.BooleanField(default=False)
    graduation_certificate_approved = models.BooleanField(default=False)
    post_graduation_certificate_approved = models.BooleanField(default=False)
    additional_certificate_1_approved = models.BooleanField(default=False)
    additional_certificate_2_approved = models.BooleanField(default=False)
    additional_certificate_3_approved = models.BooleanField(default=False)

    
    # Experience
    experience_letter_1 = models.FileField(upload_to=application_upload_path, null=True, blank=True)
    experience_letter_1_approved = models.BooleanField(default=False)
    experience_letter_2 = models.FileField(upload_to=application_upload_path, null=True, blank=True)
    experience_letter_2_approved = models.BooleanField(default=False)
    offer_letter_1 = models.FileField(upload_to=application_upload_path, null=True, blank=True)
    offer_letter_1_approved = models.BooleanField(default=False)
    offer_letter_2 = models.FileField(upload_to=application_upload_path, null=True, blank=True)
    offer_letter_2_approved = models.BooleanField(default=False)
    relieving_letter = models.FileField(upload_to=application_upload_path, null=True, blank=True)
    relieving_letter_approved = models.BooleanField(default=False)
    increment_letter = models.FileField(upload_to=application_upload_path, null=True, blank=True)   
    increment_letter_approved = models.BooleanField(default=False)

    joining_docs_status = models.CharField(
        max_length=20, choices=STATUS_CHOICES, default="pending"
    )
    joining_docs_remarks = models.TextField(blank=True, null=True)
    salary_annexure = models.FileField(upload_to=application_upload_path, null=True, blank=True)
    salary_annexure_approved = models.BooleanField(default=False)
    created_offer_letter = models.FileField(upload_to=application_upload_path, null=True, blank=True)
    created_offer_letter_approved = models.BooleanField(default=False)
    reupload_docuemnts = models.TextField(null=True,blank=True)
    reupload_docuemnts_list = models.JSONField(null=True,blank=True,default=list)

    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(default=timezone.now)
    document_approved_at = models.DateTimeField(null=True, blank=True)
    annexure_uploaded_at = models.DateTimeField(null=True, blank=True)
    annexure_rejection_at = models.DateTimeField(null=True, blank=True)
    annexure_approved_at = models.DateTimeField(null=True, blank=True)


class ApprovalNote(models.Model):
    STATUS_CHOICES = [
    # Submission
    ("received", "Received"),
    ("duplicate_rejected","Duplicate Rejected"),
    # Screening & Interview
    ("shortlisted", "Shortlisted"),
    ("interview_pending_1", "HR Interview Pending"),
    ("interview_done_1", "HR Interview Completed"),
    ("interview_rejected_1", "Rejected After HR Interview"),
    ("interview_next_2", "Shortlisted For Techninal Round"),
    ("interview_pending_2", "Technical Interview Pending"),
    ("interview_done_2", "Technical Interview Completed"),
    ("interview_rejected_2", "Rejected After technical Interview"),
    ("interview_next_3", "Shortlisted For Case Study Round"),
    ("interview_pending_3", "Case Study Interview Pending"),
    ("interview_done_3", "Case Study Interview Completed"),
    ("interview_rejected_3", "Rejected After Case Study Interview"),
    ("interview_next_final", "Shortlisted For Final Round"),
    ("interview_pending_final", "Final Interview Pending"),
    ("interview_done_final", "Final Round Of Interview Completed"),
    ("interview_rejected_final", "Rejected After Final Interview"),
    ("interview_next_management_client", "Shortlisted For Management / Client Interview"),
    ("interview_pending_management_client", "Management / Client Interview Pending"),
    ("interview_done_management_client", "Management / Client Interview Completed"),
    ("interview_rejected_management_client", "Rejected After Management / Client Interview"),
    # Approval Stage
    ("consolidated_result_review","Under HR Review"),
    ("selected", "Selected"),
    ("approval_pending", "Approval Pending (Sent For Approval)"),
    ("approved", "Approved by Hiring Manager"),
    ("approval_rejected", "Rejected During Approval"),
    # SALARY ANNEXURE FLOW
    ("salary_annexure_prep", "Salary Annexure Under Preparation"),
    ("salary_annexure_review", "Salary Annexure Under Review"),
    ("approved_annexure", "Salary Annexure Approved"),
    ("rejected_annexure", "Salary Annexure Rejected"),
    # Offer Stage
    ("offer_pending", "Offer Preparation Pending"),
    ("offer_sent", "Offer Drafted to Zoho Sign"),
    ("offer_accepted", "Offer Accepted"),
    ("offer_rejected", "Offer Rejected by Candidate"),
    # JOINING DOCUMENT FLOW
    ("docs_pending", "Joining Documents Pending"),
    ("docs_uploaded", "Joining Documents Uploaded"),
    ("review_docs", "Document Review In Progress"),
    ("docs_approved", "Documents Approved"),
    ("docs_incomplete", "Documents Incomplete"),
    ("docs_unclear", "Documents Unclear"),
    # JOINING FLOW
    ("joining_pending", "Joining Pending"),
    ("joining_poned", "Joining Postponed"),
    ("joined", "Joined"),
    # POST-JOINING TERMINATION
    ("terminated_bgv", "Terminated – BGV"),
    ("terminated_misconduct", "Terminated – Misconduct"),
    ("terminated_other", "Terminated – Other Reason"),
    # General Rejection (fallback)
    ("rejected", "Rejected"),
    ("backed_out", "Backed Out"),
]
    
    BGV_STATUS_CHOICES = [
        ("pending_schedule", "Pending Schedule"),

        # Active states
        ("initiated", "BGV Initiated"),
        ("pending", "Pending Verification"),
        ("in_progress", "BGV In Progress"),
        ("under_review", "Under Review"),
        ("insufficiency_raised", "Insufficiency Raised"),
        ("data_insufficient", "Data Insufficient"),
        ("awaiting_candidate_input", "Awaiting Candidate Input"),
        ("awaiting_employer_response", "Awaiting Employer Response"),
        ("awaiting_university_response", "Awaiting University Response"),
        ("awaiting_court_response", "Awaiting Court Response"),

        # Successful / terminal states
        ("clear", "BGV Clear"),
        ("completed", "BGV Completed"),
        ("closed", "BGV Closed"),
        ("verified", "Verified"),
        ("unable_to_verify", "Unable To Verify"),
        ("discrepancy", "Discrepancy Found"),

        # Failure states
        ("failed", "BGV Failed"),
        ("cancelled", "BGV Cancelled"),
        ("rejected", "BGV Rejected"),
        ("expired", "BGV Expired"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    candidate = models.ForeignKey(
        "jobs.JobApplication",
        on_delete=models.CASCADE,
        related_name="approval_notes"
    )

    manager = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="approval_notes"
    )

    created_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        related_name="created_approval_notes"
    )

    # 🔹 Snapshot JSON (EMAIL = UI)
    payload = models.JSONField()

    status = models.CharField(
        max_length=255,
        default="approval_pending",
        choices=STATUS_CHOICES
    )
    
    bgv_status = models.CharField(
        max_length=50,
        default="pending_schedule",
        choices=BGV_STATUS_CHOICES
    )
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(default=timezone.now,null=True,blank=True)
    approved_at = models.DateTimeField(default=timezone.now,null=True,blank=True)
    rejected_at = models.DateTimeField(default=timezone.now,null=True,blank=True)

    class Meta:
        ordering = ["-created_at"]

class SalaryAnnexure(models.Model):
    STATUS_CHOICES = [
        ("draft", "Draft"),
        ("sent", "Sent for Approval"),
        ("approved", "Approved"),
        ("rejected", "Rejected"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    job_application = models.OneToOneField(
        JobApplication,
        on_delete=models.CASCADE,
        related_name="salary_annexure"
    )

    prepared_by = models.ForeignKey(
        'accounts.User',
        on_delete=models.SET_NULL,
        null=True,
        related_name="prepared_annexures"
    )

    reviewed_by = models.ForeignKey(
        'accounts.User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="reviewed_annexures"
    )

    designation = models.CharField(max_length=255)
    department = models.CharField(max_length=255, blank=True, null=True)
    grade = models.CharField(max_length=10, blank=True, null=True)
    pf_mode = models.CharField(max_length=30, blank=True, null=True)
    variable_bonus_rate = models.CharField(max_length=50, blank=True, null=True)
    is_custom_bonus_rate = models.BooleanField(default=False)
    effective_from = models.DateField()

    gross_monthly = models.DecimalField(max_digits=12, decimal_places=2)
    ctc_annual = models.DecimalField(max_digits=14, decimal_places=2)
    net_monthly = models.DecimalField(max_digits=12, decimal_places=2)

    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default="draft"
    )

    rejection_reason = models.TextField(blank=True, null=True)
    notes = models.TextField(blank=True, null=True)
    custom_annexure_notes = models.JSONField(blank=True, null=True)
    candidate_portal_token = models.CharField(max_length=64, unique=True, blank=True, null=True, db_index=True)
    candidate_portal_sent_at = models.DateTimeField(blank=True, null=True)
    candidate_responded_at = models.DateTimeField(blank=True, null=True)

    revision_count = models.PositiveIntegerField(default=0)

    basic_da = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    basket_allowances = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    hra = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    medical_allowance = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    leave_travel_allowance = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    telephone_internet_allowance = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    books_periodicals = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    uniform_allowance = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    driver_salary = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    car_maintenance = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    meals_allowance = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    special_allowance = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    children_education_allowance = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    conveyance_allowance = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    employer_pf = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    employer_insurance = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    employer_variable_component = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    employer_gratuity = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    employer_esic = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    employer_total = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    employee_pf = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    employee_pt = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    employee_esic = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    employee_total = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    updated_at = models.DateTimeField(default=timezone.now)
    created_at = models.DateTimeField(default=timezone.now)

    def __str__(self):
        return f"{self.job_application} | Salary Annexure"

class SalaryComponent(models.Model):
    COMPONENT_TYPE = [
        ("earning", "Earning"),
        ("employer_contribution", "Employer Contribution"),
        ("employee_contribution", "Employee Contribution"),
    ]

    annexure = models.ForeignKey(
        SalaryAnnexure,
        on_delete=models.CASCADE,
        related_name="components"
    )

    name = models.CharField(max_length=255)
    component_type = models.CharField(max_length=30, choices=COMPONENT_TYPE)

    monthly_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    annual_amount = models.DecimalField(max_digits=14, decimal_places=2, default=0)

    is_statutory = models.BooleanField(default=False)

    order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["order"]

    def __str__(self):
        return self.name

class SalaryAnnexureHistory(models.Model):
    ACTION_CHOICES = [
        ("created", "Created"),
        ("sent", "Sent for Approval"),
        ("revised", "Revised"),
        ("approved", "Approved"),
        ("rejected", "Rejected"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    annexure = models.ForeignKey(
        SalaryAnnexure,
        on_delete=models.CASCADE,
        related_name="history"
    )

    action = models.CharField(max_length=20, choices=ACTION_CHOICES)

    performed_by = models.ForeignKey(
        'accounts.User',
        on_delete=models.SET_NULL,
        null=True
    )

    remarks = models.TextField(blank=True, null=True)

    snapshot = models.JSONField(
        help_text="Snapshot of salary annexure at the time of action"
    )

    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.annexure} - {self.action}"

class OfferDocument(models.Model):
    STATUS_CHOICES = [
        ("draft", "Draft"),
        ("sent", "Sent"),
        ("viewed", "Viewed"),
        ("signed", "Signed"),
        ("completed", "Completed"),
        ("declined", "Declined"),
        ("expired", "Expired"),
        ("cancelled", "Cancelled"),
        ("failed", "Failed"),
    ]
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    application = models.ForeignKey(JobApplication, on_delete=models.CASCADE)
    zoho_document_id = models.CharField(max_length=255, null=True, blank=True)
    status = models.CharField(
        max_length=50,
        choices=STATUS_CHOICES,
        default="draft"
    )
    sent_at = models.DateTimeField(null=True, blank=True)
    signed_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    signed_file = models.FileField(upload_to="signed_docs/", null=True, blank=True)
    raw_response = models.JSONField(null=True, blank=True)
    version = models.PositiveIntegerField(default=1)
    is_latest = models.BooleanField(default=True)
    offer_fields = models.JSONField(blank=True, null=True)
    notes = models.TextField(blank=True, null=True)
    created_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_offer_documents",
    )
    updated_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="updated_offer_documents",
    )

    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "offer_documents"
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.application.candidate_name} (v{self.version})"


class OfferLetterHistory(models.Model):
    ACTION_CHOICES = [
        ("created", "Created"),
        ("updated", "Updated"),
        ("new_version", "New Version Saved"),
        ("sent", "Sent"),
        ("resent", "Resent"),
        ("recalled", "Recalled"),
        ("signed", "Signed"),
        ("declined", "Declined"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    offer_document = models.ForeignKey(
        OfferDocument,
        on_delete=models.CASCADE,
        related_name="history",
    )
    version = models.PositiveIntegerField(default=1)
    action = models.CharField(max_length=25, choices=ACTION_CHOICES)
    performed_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
    )
    remarks = models.TextField(blank=True, null=True)
    snapshot = models.JSONField(
        help_text="Snapshot of editable offer letter fields at the time of action"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.offer_document} - {self.action}"

class DocuSignOffer(models.Model):
    STATUS_CHOICES = [
        ('pending', 'Pending'),
        ('sent', 'Sent'),
        ('signed', 'Signed'),
        ('declined', 'Declined'),
        ('voided', 'Voided'),
        ('error', 'Error'),
    ]
    
    job_application = models.OneToOneField(JobApplication, on_delete=models.CASCADE, related_name='docusign_offer')
    envelope_id = models.CharField(max_length=100, unique=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending')
    signer_email = models.EmailField()
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(default=timezone.now)
    signed_date = models.DateTimeField(null=True, blank=True)
    signed_url = models.URLField(null=True, blank=True)  # For completed envelopes

    def __str__(self):
        return f"DocuSign Offer for {self.job_application.candidate_name} - {self.status}"


class EmailLog(models.Model):
    """Audit log for every email sent through the system."""

    EMAIL_TYPE_CHOICES = [
        ("candidate", "Candidate Notification"),
        ("internal", "Internal Notification"),
        ("approval", "Approval Request"),
        ("offer", "Offer Letter"),
        ("feedback", "Feedback Reminder"),
        ("assignment", "Job Assignment"),
        ("other", "Other"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    # Who received the email
    recipient_email = models.EmailField(help_text="Primary recipient email address")
    cc_emails = models.JSONField(default=list, blank=True, help_text="List of CC email addresses")

    # What was sent
    subject = models.CharField(max_length=500)
    body_text = models.TextField(blank=True, help_text="Plain text body")
    body_html = models.TextField(blank=True, help_text="HTML body content")

    # Why it was sent
    event = models.CharField(max_length=100, help_text="The event/stage that triggered this email (e.g., joined, shortlisted)")
    email_type = models.CharField(max_length=20, choices=EMAIL_TYPE_CHOICES, default="other")

    # Linked candidate (optional)
    candidate = models.ForeignKey(
        JobApplication,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="email_logs",
        help_text="Linked candidate application, if applicable"
    )

    # Status
    status = models.CharField(
        max_length=20,
        choices=[("sent", "Sent"), ("failed", "Failed"), ("skipped", "Skipped")],
        default="sent"
    )
    error_message = models.TextField(blank=True, null=True)

    sent_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "email_logs"
        ordering = ["-sent_at"]
        indexes = [
            models.Index(fields=["recipient_email"]),
            models.Index(fields=["event"]),
            models.Index(fields=["sent_at"]),
            models.Index(fields=["candidate"]),
        ]

    def __str__(self):
        return f"{self.subject} → {self.recipient_email} ({self.event})"


class WhatsAppLog(models.Model):
    """Audit log for every WhatsApp message sent through the system."""

    MESSAGE_TYPE_CHOICES = [
        ("text", "Text"),
        ("document", "Document"),
        ("image", "Image"),
        ("location", "Location"),
        ("contact", "Contact"),
        ("other", "Other"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    # Who received the WhatsApp message
    recipient_phone = models.CharField(max_length=50, help_text="Recipient phone number")

    # What was sent
    message_text = models.TextField(blank=True, help_text="Text content or caption")
    message_type = models.CharField(max_length=20, choices=MESSAGE_TYPE_CHOICES, default="text")
    file_url = models.TextField(blank=True, null=True, help_text="Attachment URL (for document/image)")
    filename = models.CharField(max_length=255, blank=True, null=True, help_text="Attachment file name")

    # Why it was sent
    event = models.CharField(max_length=100, default="unknown", help_text="The event/stage that triggered this WhatsApp message")

    # Linked candidate (optional)
    candidate = models.ForeignKey(
        JobApplication,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="whatsapp_logs",
        help_text="Linked candidate application, if applicable"
    )

    # Status
    status = models.CharField(
        max_length=20,
        choices=[("sent", "Sent"), ("failed", "Failed"), ("skipped", "Skipped")],
        default="sent"
    )
    error_message = models.TextField(blank=True, null=True)

    sent_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "whatsapp_logs"
        ordering = ["-sent_at"]
        indexes = [
            models.Index(fields=["recipient_phone"]),
            models.Index(fields=["event"]),
            models.Index(fields=["sent_at"]),
            models.Index(fields=["candidate"]),
        ]

    def __str__(self):
        return f"{self.recipient_phone} ({self.message_type}) → {self.event} [{self.status}]"


class OnboardingForm(models.Model):
    """
    Stores the full onboarding initiation form submitted by HR
    when creating the Zoho ManageEngine IT ticket.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    job_application = models.OneToOneField(
        JobApplication,
        on_delete=models.CASCADE,
        related_name="onboarding_form"
    )
    submitted_by = models.ForeignKey(
        'accounts.User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="submitted_onboarding_forms"
    )

    # ManageEngine ticket reference
    ticket_ref = models.CharField(max_length=255, null=True, blank=True)

    # Form fields matching the ME onboarding form
    assets = models.CharField(max_length=255, null=True, blank=True)
    site = models.CharField(max_length=255, null=True, blank=True)
    subject = models.CharField(max_length=500, null=True, blank=True)
    first_name = models.CharField(max_length=255, null=True, blank=True)
    last_name = models.CharField(max_length=255, null=True, blank=True)
    personal_email_id = models.EmailField(null=True, blank=True)
    contact_number = models.CharField(max_length=20, null=True, blank=True)
    joining_date = models.DateField(null=True, blank=True)
    designation = models.CharField(max_length=255, null=True, blank=True)
    department = models.CharField(max_length=255, null=True, blank=True)
    employee_category = models.CharField(max_length=100, null=True, blank=True)
    center_office_location = models.CharField(max_length=255, null=True, blank=True)
    mode_for_collecting_assets = models.CharField(max_length=100, null=True, blank=True)
    team_manager = models.CharField(max_length=255, null=True, blank=True)
    work_from = models.CharField(max_length=100, null=True, blank=True)
    crafter_id = models.CharField(max_length=100, null=True, blank=True)
    emails_to_notify = models.TextField(null=True, blank=True)
    current_address = models.TextField(null=True, blank=True)
    permanent_address_aadhar = models.TextField(
        null=True, 
        blank=True, 
        verbose_name="Permanent Address (as per Aadhar)"
    )
    gender = models.CharField(
        max_length=20, 
        choices=[('Male', 'Male'), ('Female', 'Female'), ('Other', 'Other')],
        null=True, 
        blank=True
    )
    pan_number = models.CharField(max_length=10, null=True, blank=True, verbose_name="PAN Number")
    father_name = models.CharField(max_length=255, null=True, blank=True)
    age = models.PositiveIntegerField(null=True, blank=True)
    notice_period_probation = models.CharField(
        max_length=50, null=True, blank=True, verbose_name="Notice Period (On Probation)"
    )
    notice_period_confirmation = models.CharField(
        max_length=50, null=True, blank=True, verbose_name="Notice Period (Post-Confirmation)"
    )
    description = models.TextField(null=True, blank=True)
    custom_notes = models.TextField(null=True, blank=True)

    # Requester Details
    requester_id = models.CharField(max_length=255, null=True, blank=True)
    requester_name = models.CharField(max_length=255, null=True, blank=True)
    requester_email_id = models.EmailField(null=True, blank=True)

    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "onboarding_forms"
        ordering = ["-created_at"]

    def __str__(self):
        return f"Onboarding Form: {self.job_application.candidate_name}"

    def has_required_esign_preflight_fields(self):
        """
        Return True only when ALL pre-flight personal fields are populated.
        These are required by the statutory PDF templates (SA/NDA/BOND/ISMS_1/ISMS_2)
        to avoid blank fields when auto-dispatching to Zoho Sign. HANDBOOK is excluded
        from the pre-flight gate and treated as a manual-upload document.

        Missing fields block auto-dispatch in send_statutory_document_to_zoho
        (and therefore in generate_esign_documents and send_documents_for_esign).
        Non-statutory and manual-upload flows (including HANDBOOK) are unaffected.
        """
        return all(
            [
                self.gender,
                self.permanent_address_aadhar and str(self.permanent_address_aadhar).strip(),
                self.pan_number and str(self.pan_number).strip(),
                self.father_name and str(self.father_name).strip(),
                self.age is not None,
                self.notice_period_probation and str(self.notice_period_probation).strip(),
                self.notice_period_confirmation and str(self.notice_period_confirmation).strip(),
            ]
        )


class OnboardingFormAttachment(models.Model):
    """
    Stores file attachments uploaded alongside the OnboardingForm.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    onboarding_form = models.ForeignKey(
        OnboardingForm,
        on_delete=models.CASCADE,
        related_name="attachments"
    )
    file = models.FileField(upload_to="onboarding_forms/attachments/")
    name = models.CharField(max_length=255, blank=True)
    size = models.BigIntegerField(null=True, blank=True)
    uploaded_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "onboarding_form_attachments"
        ordering = ["uploaded_at"]

    def __str__(self):
        return f"{self.name or self.file.name} ({self.onboarding_form.job_application.candidate_name})"




class SurveyResponse(models.Model):
    """
    Stores the actual survey answers for both Candidate Satisfaction
    and HOD surveys at the DOJ+30 milestone.
    """
    SURVEY_TYPE_CHOICES = [
        ("30_day_candidate", "30-Day Candidate Satisfaction Survey"),
        ("hod", "30-Day HOD Satisfaction Survey"),
        ("90_day_candidate", "90-Day Candidate Survey"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    job_application = models.ForeignKey(
        JobApplication,
        on_delete=models.CASCADE,
        related_name="survey_responses"
    )
    survey_type = models.CharField(max_length=20, choices=SURVEY_TYPE_CHOICES)
    respondent_name = models.CharField(max_length=255, null=True, blank=True)
    respondent_email = models.EmailField(null=True, blank=True)

    # Flexible JSON to hold all survey answers
    responses = models.JSONField(
        default=dict,
        help_text="JSON dict of question-answer pairs, e.g. {'overall_rating': 4, 'comments': '...'}"
    )

    submitted_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "survey_responses"
        ordering = ["-submitted_at"]
        unique_together = [("job_application", "survey_type")]

    def __str__(self):
        return f"{self.get_survey_type_display()} - {self.job_application.candidate_name}"


class SurveyStructure(models.Model):
    """
    Stores the customizable survey structures.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    survey_type = models.CharField(max_length=50, unique=True, help_text="e.g. 30_day_candidate, hod_junior, hod_senior, 90_day_candidate")
    structure = models.JSONField(
        default=dict,
        help_text="JSON representation of the survey structure (title, sections, questions, etc.)"
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "survey_structures"

    def __str__(self):
        return f"Structure for {self.survey_type}"

class OnboardingCall(models.Model):
    CALL_TYPE_CHOICES = (
        ("d45", "Day 45 Check-in"),
        ("d90", "Day 90 Final Review"),
    )
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    job_application = models.ForeignKey(JobApplication, on_delete=models.CASCADE, related_name="onboarding_calls")
    call_type = models.CharField(max_length=10, choices=CALL_TYPE_CHOICES)
    
    organizer_email = models.EmailField(null=True, blank=True)
    attendee_emails = models.JSONField(default=list, blank=True)
    start_time = models.DateTimeField(null=True, blank=True)
    end_time = models.DateTimeField(null=True, blank=True)
    
    meeting_id = models.CharField(max_length=512, blank=True, null=True)
    meeting_link = models.TextField(blank=True, null=True)
    mom_notes = models.TextField(blank=True)
    transcript_file = models.FileField(
        upload_to="onboarding/call_transcripts/",
        null=True,
        blank=True,
    )
    
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "onboarding_calls"
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.get_call_type_display()} - {self.job_application.candidate_name}"

class OnboardingTaskList(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    job_application = models.ForeignKey('jobs.JobApplication', on_delete=models.CASCADE, related_name='onboarding_task_lists')
    name = models.CharField(max_length=255)
    description = models.TextField(blank=True, null=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "onboarding_task_lists"
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.name} - {self.job_application.candidate_name}"

class OnboardingTask(models.Model):
    STATUS_CHOICES = [
        ("pending", "Pending"),
        ("in_progress", "In Progress"),
        ("completed", "Completed"),
        ("overdue", "Overdue")
    ]
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    task_list = models.ForeignKey(OnboardingTaskList, on_delete=models.CASCADE, related_name='tasks')
    title = models.CharField(max_length=255)
    description = models.TextField(blank=True, null=True)
    status = models.CharField(max_length=50, choices=STATUS_CHOICES, default="pending")
    assigned_to = models.ForeignKey('accounts.User', on_delete=models.SET_NULL, null=True, blank=True, related_name='assigned_onboarding_tasks')
    due_date = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "onboarding_tasks"
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.title} - {self.task_list.name}"

class DocumentEsignTask(models.Model):
    """
    One row per statutory document per candidate. Sent to Zoho Sign for signature —
    mirrors OfferDocument's zoho_document_id / status / raw_response shape, scoped to
    onboarding docs instead of the offer letter.
    """
    DOC_TYPE_CHOICES = [
        ("SA", "Service Agreement"),
        ("NDA", "NDA"),
        ("BOND", "Employment Bond"),                 # only created if job_application.bond_required
        ("ISMS_1", "ISMS Policy Part 1"),
        ("ISMS_2", "ISMS Policy Part 2"),
        ("FORM_2", "Form 2"),
        ("NOMINATION_INS", "Nomination-Insurance Form"),
        ("KRA", "KRA (Key Result Areas)"),
        ("FORM_F", "Form F"),
        ("FORM_11", "Form 11"),
        ("IT_ASSET", "IT Asset Handover / Digital Asset Confirmation"),
        ("UNDERTAKING", "Undertaking Sign-off Document"),
    ]
    STATUS_CHOICES = [
        ("pending", "Pending — File Not Yet Uploaded"),
        ("ready", "File Uploaded, Not Yet Sent"),
        ("sent", "Sent to Zoho Sign"),
        ("viewed", "Viewed by Candidate"),
        ("signed", "Signed"),
        ("completed", "Completed"),
        ("declined", "Declined"),
        ("expired", "Expired"),
        ("reminded", "Reminder Sent"),
    ]
 
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    job_application = models.ForeignKey(
        JobApplication, on_delete=models.CASCADE, related_name="esign_documents"
    )
    doc_type = models.CharField(max_length=20, choices=DOC_TYPE_CHOICES)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="pending")
 
    source_file = models.FileField(upload_to="onboarding/esign_source/", null=True, blank=True)
    signed_file = models.FileField(upload_to="onboarding/esign_signed/", null=True, blank=True)
 
    # Zoho Sign — same shape as OfferDocument
    zoho_request_id = models.CharField(max_length=255, null=True, blank=True)
    zoho_document_id = models.CharField(max_length=255, null=True, blank=True)
    raw_response = models.JSONField(null=True, blank=True)
 
    generated_at = models.DateTimeField(null=True, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    viewed_at = models.DateTimeField(null=True, blank=True)
    signed_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    reminder_sent_at = models.DateTimeField(null=True, blank=True)
    decline_reason = models.TextField(null=True, blank=True)
 
    source_meta = models.JSONField(default=dict, blank=True)  # e.g. IT asset model/serial from ME ticket
    created_at = models.DateTimeField(default=timezone.now)
 
    class Meta:
        db_table = "onboarding_document_esign_tasks"
        ordering = ["-created_at"]
        unique_together = [("job_application", "doc_type")]
 
    def __str__(self):
        return f"{self.get_doc_type_display()} - {self.job_application.candidate_name} ({self.status})"

    def reset_signature_state(self):
        if self.signed_file:
            self.signed_file.delete(save=False)
        self.signed_file = None
        self.status = "ready"
        self.zoho_request_id = None
        self.zoho_document_id = None
        self.raw_response = None
        self.sent_at = None
        self.viewed_at = None
        self.signed_at = None
        self.completed_at = None
        self.reminder_sent_at = None
        self.decline_reason = None