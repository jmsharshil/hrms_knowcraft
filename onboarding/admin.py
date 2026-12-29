from django.contrib import admin
from .models import (
    ApprovalNote, JobApplicationDocument, SalaryAnnexure, SalaryAnnexureHistory,
    SalaryComponent, OfferDocument, EmailLog, WhatsAppLog, OnboardingForm, OnboardingFormAttachment, SurveyResponse, OnboardingCall,
    OnboardingTaskList, OnboardingTask, DocumentEsignTask
)

# Register your models here.

class JobApplicationDocumentAdmin(admin.ModelAdmin):
    autocomplete_fields = ['job_application']
    list_display = ('id', 'get_candidate_name', 'joining_docs_status', 'created_at')
    search_fields = ('job_application__candidate_name', 'job_application__candidate_email')
    list_filter = ('joining_docs_status', 'created_at')

    def get_candidate_name(self, obj):
        return obj.job_application.candidate_name if obj.job_application else ''
    get_candidate_name.short_description = 'Candidate Name'
    get_candidate_name.admin_order_field = 'job_application__candidate_name'

class OfferDocumentAdmin(admin.ModelAdmin):
    autocomplete_fields = ['application']
    list_display = ('id', 'get_candidate_name', 'status', 'sent_at', 'signed_at')
    search_fields = ('application__candidate_name', 'application__candidate_email', 'zoho_document_id')
    list_filter = ('status', 'created_at')

    def get_candidate_name(self, obj):
        return obj.application.candidate_name if obj.application else ''
    get_candidate_name.short_description = 'Candidate Name'
    get_candidate_name.admin_order_field = 'application__candidate_name'


class ApprovalNoteAdmin(admin.ModelAdmin):
    autocomplete_fields = ['candidate', 'manager', 'created_by']
    list_display = (
        'id', 
        'get_candidate_name', 
        'get_candidate_email',
        'status', 
        'bgv_status',
        'manager',
        'created_by',
        'created_at',
        'approved_at',
    )
    search_fields = (
        'candidate__candidate_name', 
        'candidate__candidate_email',
        'candidate__candidate_phone',
        'manager__email',
        'manager__name',
        'created_by__email',
    )
    list_filter = (
        'status',
        'bgv_status',
        'manager',
        'created_by',
        'created_at',
        'approved_at',
        'rejected_at',
    )
    date_hierarchy = 'created_at'
    readonly_fields = ('id', 'created_at', 'updated_at', 'approved_at', 'rejected_at')
    ordering = ('-created_at',)
    list_per_page = 50

    def get_candidate_name(self, obj):
        return obj.candidate.candidate_name if obj.candidate else ''
    get_candidate_name.short_description = 'Candidate Name'
    get_candidate_name.admin_order_field = 'candidate__candidate_name'

    def get_candidate_email(self, obj):
        return obj.candidate.candidate_email if obj.candidate else ''
    get_candidate_email.short_description = 'Candidate Email'
    get_candidate_email.admin_order_field = 'candidate__candidate_email'


class SalaryAnnexureAdmin(admin.ModelAdmin):
    autocomplete_fields = ['job_application', 'prepared_by', 'reviewed_by']
    list_display = (
        'id',
        'get_candidate_name',
        'get_candidate_email',
        'designation',
        'ctc_annual',
        'gross_monthly',
        'net_monthly',
        'status',
        'prepared_by',
        'reviewed_by',
        'effective_from',
        'revision_count',
        'created_at',
    )
    search_fields = (
        'job_application__candidate_name',
        'job_application__candidate_email',
        'job_application__candidate_phone',
        'designation',
        'prepared_by__email',
        'prepared_by__name',
        'reviewed_by__email',
    )
    list_filter = (
        'status',
        'prepared_by',
        'reviewed_by',
        'effective_from',
        'created_at',
        'updated_at',
    )
    date_hierarchy = 'created_at'
    readonly_fields = ('id', 'created_at', 'updated_at')
    ordering = ('-created_at',)
    list_per_page = 50
    list_editable = ('status',)

    def get_candidate_name(self, obj):
        return obj.job_application.candidate_name if obj.job_application else ''
    get_candidate_name.short_description = 'Candidate Name'
    get_candidate_name.admin_order_field = 'job_application__candidate_name'

    def get_candidate_email(self, obj):
        return obj.job_application.candidate_email if obj.job_application else ''
    get_candidate_email.short_description = 'Candidate Email'
    get_candidate_email.admin_order_field = 'job_application__candidate_email'


class SalaryAnnexureHistoryAdmin(admin.ModelAdmin):
    list_display = (
        'id',
        'get_candidate_name',
        'action',
        'performed_by',
        'created_at',
    )
    search_fields = (
        'annexure__job_application__candidate_name',
        'annexure__job_application__candidate_email',
        'performed_by__email',
        'performed_by__name',
    )
    list_filter = (
        'action',
        'performed_by',
        'created_at',
    )
    date_hierarchy = 'created_at'
    readonly_fields = ('id', 'created_at')
    ordering = ('-created_at',)
    list_per_page = 50

    def get_candidate_name(self, obj):
        return obj.annexure.job_application.candidate_name if obj.annexure and obj.annexure.job_application else ''
    get_candidate_name.short_description = 'Candidate Name'
    get_candidate_name.admin_order_field = 'annexure__job_application__candidate_name'


class SalaryComponentAdmin(admin.ModelAdmin):
    list_display = (
        'id',
        'name',
        'component_type',
        'monthly_amount',
        'annual_amount',
        'is_statutory',
        'order',
    )
    list_filter = ('component_type', 'is_statutory')
    search_fields = ('name', 'annexure__job_application__candidate_name')
    ordering = ('annexure', 'order')
    list_per_page = 100

admin.site.register(ApprovalNote, ApprovalNoteAdmin)
admin.site.register(JobApplicationDocument, JobApplicationDocumentAdmin)
admin.site.register(SalaryAnnexure, SalaryAnnexureAdmin)
admin.site.register(SalaryComponent, SalaryComponentAdmin)
admin.site.register(SalaryAnnexureHistory, SalaryAnnexureHistoryAdmin)
# admin.site.register(DocuSignOffer)
admin.site.register(OfferDocument, OfferDocumentAdmin)


class EmailLogAdmin(admin.ModelAdmin):
    autocomplete_fields = ['candidate']
    list_display = ('id', 'recipient_email', 'get_candidate_name', 'subject', 'status', 'sent_at', 'error_message')
    list_filter = ('status', 'sent_at')
    search_fields = ('recipient_email', 'subject', 'body_text', 'error_message', 'candidate__candidate_name')
    readonly_fields = ('sent_at',)
    date_hierarchy = 'sent_at'
    ordering = ('-sent_at',)
    list_per_page = 50
    list_select_related = ('candidate',)
    actions = ['approve_and_send_emails']

    def get_candidate_name(self, obj):
        return obj.candidate.candidate_name if obj.candidate else '-'
    get_candidate_name.short_description = 'Candidate'

    def approve_and_send_emails(self, request, queryset):
        from django.core.mail import EmailMultiAlternatives
        from django.utils import timezone
        
        pending_emails = queryset.filter(status='skipped', error_message='Intercepted for debug approval')
        count = 0
        for email_log in pending_emails:
            try:
                msg = EmailMultiAlternatives(
                    subject=email_log.subject,
                    body=email_log.body_text,
                    from_email="talent@knowcraft.in",
                    to=[email_log.recipient_email],
                    cc=email_log.cc_emails if isinstance(email_log.cc_emails, list) else []
                )
                if email_log.body_html:
                    msg.attach_alternative(email_log.body_html, "text/html")
                
                msg.send()
                email_log.status = 'sent'
                email_log.sent_at = timezone.now()
                email_log.error_message = ''
                email_log.save(update_fields=['status', 'sent_at', 'error_message'])
                count += 1
            except Exception as e:
                email_log.status = 'failed'
                email_log.error_message = str(e)
                email_log.save(update_fields=['status', 'error_message'])
                
        self.message_user(request, f"Successfully approved and sent {count} emails.")
    
    approve_and_send_emails.short_description = "Approve and send selected pending emails"

admin.site.register(EmailLog, EmailLogAdmin)


class WhatsAppLogAdmin(admin.ModelAdmin):
    autocomplete_fields = ['candidate']
    list_display = ('id', 'recipient_phone', 'get_candidate_name', 'message_type', 'event', 'status', 'sent_at', 'error_message')
    list_filter = ('status', 'message_type', 'sent_at')
    search_fields = ('recipient_phone', 'message_text', 'error_message', 'candidate__candidate_name')
    readonly_fields = ('sent_at',)
    date_hierarchy = 'sent_at'
    ordering = ('-sent_at',)
    list_per_page = 50
    list_select_related = ('candidate',)
    actions = ['approve_and_send_messages']

    def get_candidate_name(self, obj):
        return obj.candidate.candidate_name if obj.candidate else '-'
    get_candidate_name.short_description = 'Candidate'

    def approve_and_send_messages(self, request, queryset):
        from django.utils import timezone
        from onboarding.utils.sender import SEND_QUEUE
        
        pending_messages = queryset.filter(status='skipped', error_message='Intercepted for debug approval')
        count = 0
        for log in pending_messages:
            try:
                if log.message_type == 'document' and log.file_url:
                    payload = {"to": log.recipient_phone, "documentUrl": log.file_url, "fileName": log.filename or "Document.pdf"}
                    if log.message_text:
                        payload["text"] = log.message_text
                elif log.message_type == 'image' and log.file_url:
                    payload = {"to": log.recipient_phone, "imageUrl": log.file_url}
                    if log.message_text:
                        payload["text"] = log.message_text
                else:
                    payload = {"to": log.recipient_phone, "text": log.message_text}
                
                payload["_log_id"] = str(log.id)
                SEND_QUEUE.enqueue(payload)
                log.status = 'sent'
                log.sent_at = timezone.now()
                log.error_message = ''
                log.save(update_fields=['status', 'sent_at', 'error_message'])
                count += 1
            except Exception as e:
                log.status = 'failed'
                log.error_message = str(e)
                log.save(update_fields=['status', 'error_message'])
                
        self.message_user(request, f"Successfully approved and queued {count} WhatsApp messages.")
    
    approve_and_send_messages.short_description = "Approve and send selected pending WhatsApp messages"


admin.site.register(WhatsAppLog, WhatsAppLogAdmin)


class OnboardingFormAttachmentInline(admin.TabularInline):
    model = OnboardingFormAttachment
    extra = 0
    readonly_fields = ('id', 'uploaded_at', 'size')


class OnboardingFormAdmin(admin.ModelAdmin):
    autocomplete_fields = ['job_application', 'submitted_by']
    list_display = (
        'id', 'get_candidate_name', 'ticket_ref', 'designation',
        'department', 'work_from', 'employee_category', 'joining_date', 'created_at'
    )
    search_fields = (
        'job_application__candidate_name', 'job_application__candidate_email',
        'ticket_ref', 'first_name', 'last_name', 'crafter_id', 'personal_email_id',
        'requester_name', 'requester_email_id'
    )
    list_filter = ('department', 'work_from', 'employee_category', 'site', 'created_at')
    readonly_fields = ('id', 'created_at')
    raw_id_fields = ('job_application', 'submitted_by')
    date_hierarchy = 'created_at'
    ordering = ('-created_at',)
    list_per_page = 50
    list_select_related = ('job_application', 'submitted_by')
    inlines = [OnboardingFormAttachmentInline]
    fieldsets = (
        ('Candidate & Submission Info', {
            'fields': (
                'id', 'job_application', 'submitted_by', 'ticket_ref',
                'requester_id', 'requester_name', 'requester_email_id', 'created_at'
            )
        }),
        ('Candidate Details', {
            'fields': (
                'first_name', 'last_name', 'personal_email_id', 'contact_number',
                'current_address', 'crafter_id'
            )
        }),
        ('Role & Work Info', {
            'fields': (
                'designation', 'department', 'employee_category',
                'work_from', 'center_office_location', 'joining_date'
            )
        }),
        ('IT / Assets', {
            'fields': ('assets', 'site', 'mode_for_collecting_assets', 'team_manager')
        }),
        ('Communication', {
            'fields': ('subject', 'emails_to_notify', 'description', 'custom_notes')
        }),
        ('E-Sign Pre-Flight Details', {
            'fields': (
                'gender', 'permanent_address_aadhar', 'pan_number',
                'father_name', 'age',
                'notice_period_probation', 'notice_period_confirmation',
            )
        }),
    )

    def get_candidate_name(self, obj):
        return obj.job_application.candidate_name if obj.job_application else ''
    get_candidate_name.short_description = 'Candidate Name'
    get_candidate_name.admin_order_field = 'job_application__candidate_name'


class SurveyResponseAdmin(admin.ModelAdmin):
    autocomplete_fields = ['job_application']
    list_display = (
        'id', 'get_candidate_name', 'get_candidate_email',
        'survey_type', 'respondent_name', 'respondent_email', 'submitted_at'
    )
    search_fields = (
        'job_application__candidate_name', 'job_application__candidate_email',
        'respondent_name', 'respondent_email'
    )
    list_filter = ('survey_type', 'submitted_at')
    readonly_fields = ('id', 'submitted_at', 'responses')
    raw_id_fields = ('job_application',)
    date_hierarchy = 'submitted_at'
    ordering = ('-submitted_at',)
    list_per_page = 50
    list_select_related = ('job_application',)
    fieldsets = (
        ('Survey Info', {
            'fields': ('id', 'job_application', 'survey_type', 'submitted_at')
        }),
        ('Respondent', {
            'fields': ('respondent_name', 'respondent_email')
        }),
        ('Responses (JSON)', {
            'fields': ('responses',),
            'classes': ('collapse',)
        }),
    )

    def get_candidate_name(self, obj):
        return obj.job_application.candidate_name if obj.job_application else ''
    get_candidate_name.short_description = 'Candidate Name'
    get_candidate_name.admin_order_field = 'job_application__candidate_name'

    def get_candidate_email(self, obj):
        return obj.job_application.candidate_email if obj.job_application else ''
    get_candidate_email.short_description = 'Candidate Email'
    get_candidate_email.admin_order_field = 'job_application__candidate_email'


class OnboardingCallAdmin(admin.ModelAdmin):
    autocomplete_fields = ['job_application']
    list_display = (
        'id', 'get_candidate_name', 'call_type', 'organizer_email',
        'start_time', 'end_time', 'get_has_meeting_link', 'created_at'
    )
    search_fields = (
        'job_application__candidate_name', 'job_application__candidate_email',
        'organizer_email', 'meeting_id'
    )
    list_filter = ('call_type', 'created_at')
    readonly_fields = ('id', 'created_at', 'meeting_link')
    raw_id_fields = ('job_application',)
    date_hierarchy = 'created_at'
    ordering = ('-created_at',)
    list_per_page = 50
    list_select_related = ('job_application',)
    fieldsets = (
        ('Call Info', {
            'fields': ('id', 'job_application', 'call_type', 'created_at')
        }),
        ('Schedule', {
            'fields': ('organizer_email', 'start_time', 'end_time')
        }),
        ('Teams Meeting', {
            'fields': ('meeting_id', 'meeting_link')
        }),
        ('Attendees & Notes', {
            'fields': ('attendee_emails', 'mom_notes', 'transcript_file')
        }),
    )

    def get_candidate_name(self, obj):
        return obj.job_application.candidate_name if obj.job_application else ''
    get_candidate_name.short_description = 'Candidate Name'
    get_candidate_name.admin_order_field = 'job_application__candidate_name'

    def get_has_meeting_link(self, obj):
        return bool(obj.meeting_link)
    get_has_meeting_link.short_description = 'Has Meeting Link'
    get_has_meeting_link.boolean = True


class OnboardingTaskListAdmin(admin.ModelAdmin):
    autocomplete_fields = ['job_application']
    list_display = ('id', 'job_application', 'name', 'created_at')
    search_fields = ('name', 'job_application__candidate_name')
    readonly_fields = ('id', 'created_at', 'updated_at')
    list_filter = ('created_at',)

class OnboardingTaskAdmin(admin.ModelAdmin):
    autocomplete_fields = ['task_list', 'assigned_to']
    list_display = ('id', 'task_list', 'title', 'status', 'due_date', 'assigned_to')
    search_fields = ('title', 'task_list__job_application__candidate_name')
    list_filter = ('status', 'due_date', 'created_at')
    readonly_fields = ('id', 'created_at', 'updated_at')

admin.site.register(OnboardingForm, OnboardingFormAdmin)
admin.site.register(SurveyResponse, SurveyResponseAdmin)
admin.site.register(OnboardingCall, OnboardingCallAdmin)
admin.site.register(OnboardingTaskList, OnboardingTaskListAdmin)
admin.site.register(OnboardingTask, OnboardingTaskAdmin)

@admin.register(DocumentEsignTask)
class DocumentEsignTaskAdmin(admin.ModelAdmin):
    autocomplete_fields = ['job_application']
    list_display = ('id', 'job_application', 'doc_type', 'status', 'created_at')
    search_fields = ('job_application__candidate_name', 'doc_type')
    list_filter = ('status', 'doc_type', 'created_at')
    readonly_fields = ('id', 'created_at')

from .models import SurveyStructure

@admin.register(SurveyStructure)
class SurveyStructureAdmin(admin.ModelAdmin):
    list_display = ('id', 'survey_type', 'updated_at')
    search_fields = ('survey_type',)
    list_filter = ('survey_type', 'updated_at')
    readonly_fields = ('id', 'updated_at')
    fieldsets = (
        ('Info', {
            'fields': ('id', 'survey_type', 'updated_at')
        }),
        ('Structure (JSON)', {
            'fields': ('structure',)
        }),
    )
