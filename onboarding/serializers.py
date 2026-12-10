from rest_framework import serializers
from .models import DocuSignOffer, JobApplicationDocument,SalaryAnnexure,SalaryAnnexureHistory,SalaryComponent,EmailLog, WhatsAppLog, OnboardingTask, OnboardingTaskList, DocumentEsignTask
from jobs.models import JobApplication
# class CandidateSerializer(serializers.ModelSerializer):
#     class Meta:
#         model = Candidate
#         fields = [
#             'id', 'name', 'email', 'phone', 'stage', 'joining_date', 'created_at', 'updated_at','job'
#         ]
#         read_only_fields = ['id', 'created_at', 'updated_at']

#     def validate_stage(self, value):
#         valid_stages = [choice[0] for choice in Candidate.CHOICES]
#         if value not in valid_stages:
#             raise serializers.ValidationError("Invalid stage")
#         return value

class JobApplicationDocumentSerializer(serializers.ModelSerializer):
    class Meta:
        offer_letter_uploaded = serializers.SerializerMethodField()
        salary_annexure_uploaded = serializers.SerializerMethodField()
        model = JobApplicationDocument
        fields = "__all__"
        read_only_fields = (
            "id","job_application"
            "joining_docs_status","created_at","updated_at","offer_letter_uploaded"
        )

    def get_salary_annexure_uploaded(self,obj):
        request = self.context.get('request')
        if not request or not request.user.is_authenticated:
            return False

        return obj.salary_annexure is not None
    
    def get_offer_letter_uploaded(self,obj):
        request = self.context.get('request')
        if not request or not request.user.is_authenticated:
            return False

        return obj.created_offer_letter is not None

# class JobCreateSerializer(serializers.ModelSerializer):
#     class Meta:
#         model = Job
#         fields = [
#             'id',
#             # 'mrf',
#             'name',
#             'company'
#         ]

    # def validate_mrf(self, value):
    #     if not MRF.objects.filter(id=value.id).exists():
    #         raise serializers.ValidationError("MRF not found.")
    #     return value

    # def create(self, validated_data):
    #     # ----- Auto generate job code -----
    #     last = Job.objects.all().count() + 1
    #     validated_data['job_code'] = f"JOB-{last:05d}"

    #     return super().create(validated_data)
class SalaryComponentSerializer(serializers.ModelSerializer):
    class Meta:
        model = SalaryComponent
        exclude = ("annexure",)

def _reconcile_salary_annexure_fields(data, base_instance=None):
    """
    Reconcile SalaryAnnexure component & aggregate fields before persistence so
    `basket_allowances`, `gross_monthly`, `employer_total`, `employee_total`,
    `ctc_annual`, and `net_monthly` are always mathematically exact.
    """
    from decimal import Decimal
    from types import SimpleNamespace
    from .utils.pdf_maker import (
        calculate_salary_annexure_from_ctc,
        compute_offer_compensation,
    )

    annexure_numeric_fields = (
        "basic_da", "basket_allowances", "hra", "medical_allowance",
        "leave_travel_allowance", "telephone_internet_allowance",
        "books_periodicals", "uniform_allowance", "driver_salary",
        "car_maintenance", "meals_allowance", "special_allowance",
        "children_education_allowance", "conveyance_allowance",
        "gross_monthly", "employer_pf", "employer_insurance",
        "employer_variable_component", "employer_gratuity", "employer_esic",
        "employer_total", "employee_pf", "employee_pt", "employee_esic",
        "employee_total", "net_monthly", "ctc_annual",
    )

    merged = {}
    for f in annexure_numeric_fields:
        if f in data and data[f] is not None:
            merged[f] = float(data[f])
        elif base_instance is not None:
            merged[f] = float(getattr(base_instance, f, 0) or 0)
        else:
            merged[f] = 0.0

    # If only CTC was submitted (no earnings supplied), compute full demo-PDF breakdown
    has_earnings = merged["basic_da"] > 0 or (
        sum(merged[k] for k in (
            "hra", "medical_allowance", "leave_travel_allowance",
            "telephone_internet_allowance", "books_periodicals",
            "uniform_allowance", "driver_salary", "car_maintenance",
            "meals_allowance", "special_allowance",
            "children_education_allowance", "conveyance_allowance",
            "basket_allowances",
        )) > 0
    )
    if not has_earnings and merged["gross_monthly"] <= 0 and merged["ctc_annual"] > 0:
        calc = calculate_salary_annexure_from_ctc(merged["ctc_annual"])
        for k, v in calc.items():
            if k in annexure_numeric_fields:
                data[k] = Decimal(str(round(float(v), 2)))
        return data

    comp = compute_offer_compensation(SimpleNamespace(**merged))
    reconciled_map = {
        "basic_da": comp["basic_m"],
        "hra": comp["hra_m"],
        "children_education_allowance": comp["child_edu_m"],
        "telephone_internet_allowance": comp["tel_m"],
        "leave_travel_allowance": comp["lta_m"],
        "meals_allowance": comp["meal_m"],
        "conveyance_allowance": comp["conveyance_m"],
        "books_periodicals": comp["books_m"],
        "special_allowance": comp["special_m"],
        "basket_allowances": comp["basket_m"],
        "gross_monthly": comp["gross_m"],
        "employer_total": comp["emp_total_m"],
        "employee_total": comp["ee_total_m"],
        "net_monthly": comp["net_m"],
        "ctc_annual": comp["ctc_a"],
    }
    for k, v in reconciled_map.items():
        data[k] = Decimal(str(round(float(v), 2)))
    return data


class SalaryAnnexureSerializer(serializers.ModelSerializer):
    candidate_id = serializers.UUIDField(write_only=True)
    annexure_id = serializers.UUIDField(source="id", read_only=True)
    components = SalaryComponentSerializer(many=True, required=False)
    gross_monthly = serializers.DecimalField(max_digits=12, decimal_places=2, required=False)
    net_monthly = serializers.DecimalField(max_digits=12, decimal_places=2, required=False)

    class Meta:
        model = SalaryAnnexure
        fields = [
            "annexure_id","job_application","designation","effective_from","gross_monthly",
            "ctc_annual","net_monthly","notes","status","revision_count",
            "components","created_at","updated_at","candidate_id","components",
            "basic_da","basket_allowances","hra","medical_allowance","leave_travel_allowance",
            "telephone_internet_allowance","books_periodicals","uniform_allowance","driver_salary",
            "car_maintenance","meals_allowance","special_allowance","children_education_allowance",
            "conveyance_allowance","employer_pf","employer_insurance","employer_variable_component",
            "employer_gratuity","employer_esic","employer_total","employee_pf","employee_pt",
            "employee_esic","employee_total"
        ]
        read_only_fields = [
            "annexure_id",
            "job_application",
            "status",
            "reviewed_by",
            "revision_count",
            "created_at",
            "updated_at",
        ]

    def create(self, validated_data):
        job_app_id = validated_data.pop("candidate_id")
        components = validated_data.pop("components", [])
        job_app = JobApplication.objects.filter(id=job_app_id).first()
        if not job_app:
            raise serializers.ValidationError(
                f"Job Application with id '{job_app_id}' doesn't exist."
            )
        _reconcile_salary_annexure_fields(validated_data)
        annexure, created = SalaryAnnexure.objects.get_or_create(
            job_application=job_app,
            defaults=validated_data
        )
        for comp in components:
            SalaryComponent.objects.create(
                annexure=annexure,
                **comp
            )
        if not created:
            raise serializers.ValidationError(
                "Salary Annexure already exists for this Job Application."
            )

        return annexure
    
    def update(self, instance, validated_data):

        # if instance.status != "draft":
        #     raise serializers.ValidationError("Only draft annexure can be updated. Use revise after rejection.")
        
        components = validated_data.pop("components", None)
        _reconcile_salary_annexure_fields(validated_data, base_instance=instance)

        # update annexure fields
        for attr, value in validated_data.items():
            setattr(instance, attr, value)

        instance.save()

        # update components if provided
        if components is not None:
            instance.components.all().delete()

            for comp in components:
                SalaryComponent.objects.create(
                    annexure=instance,
                    **comp
                )

        return instance

class SalaryAnnexureHistorySerializer(serializers.ModelSerializer):
    performed_by_name = serializers.SerializerMethodField()

    class Meta:
        model = SalaryAnnexureHistory
        fields = [
            "id",
            "action",
            "performed_by",
            "performed_by_name",
            "remarks",
            "snapshot",
            "created_at",
        ]
        read_only_fields = fields

    def get_performed_by_name(self, obj):
        if obj.performed_by:
            return obj.performed_by.name
        return None

class DocuSignOfferSerializer(serializers.ModelSerializer):
    class Meta:
        model = DocuSignOffer
        fields = '__all__'


class EmailLogSerializer(serializers.ModelSerializer):
    candidate_name = serializers.SerializerMethodField()

    class Meta:
        model = EmailLog
        fields = [
            "id",
            "recipient_email",
            "cc_emails",
            "subject",
            "body_text",
            "body_html",
            "event",
            "email_type",
            "candidate",
            "candidate_name",
            "status",
            "error_message",
            "sent_at"
        ]

    def get_candidate_name(self, obj):
        if obj.candidate:
            return obj.candidate.candidate_name
        return None


class WhatsAppLogSerializer(serializers.ModelSerializer):
    candidate_name = serializers.SerializerMethodField()

    class Meta:
        model = WhatsAppLog
        fields = [
            "id",
            "recipient_phone",
            "message_text",
            "message_type",
            "file_url",
            "filename",
            "event",
            "candidate",
            "candidate_name",
            "status",
            "error_message",
            "sent_at",
        ]

    def get_candidate_name(self, obj):
        if obj.candidate:
            return obj.candidate.candidate_name
        return None

class OnboardingTaskSerializer(serializers.ModelSerializer):
    task_list_name = serializers.CharField(source='task_list.name', read_only=True)
    assigned_to_name = serializers.CharField(source='assigned_to.name', read_only=True)

    class Meta:
        model = OnboardingTask
        fields = '__all__'
        extra_kwargs = {
            'task_list': {'required': False}
        }

class OnboardingTaskListSerializer(serializers.ModelSerializer):
    job_application_name = serializers.CharField(source='job_application.candidate_name', read_only=True)
    tasks = OnboardingTaskSerializer(many=True, required=False)

    class Meta:
        model = OnboardingTaskList
        fields = '__all__'

    def create(self, validated_data):
        tasks_data = validated_data.pop('tasks', [])
        task_list = super().create(validated_data)
        for task_data in tasks_data:
            OnboardingTask.objects.create(task_list=task_list, **task_data)
        return task_list

class DocumentEsignTaskSerializer(serializers.ModelSerializer):
    candidate_name = serializers.CharField(source='job_application.candidate_name', read_only=True)
    doc_type_display = serializers.CharField(source='get_doc_type_display', read_only=True)
    source_file_url = serializers.SerializerMethodField()
    signed_file_url = serializers.SerializerMethodField()
 
    class Meta:
        model = DocumentEsignTask
        fields = '__all__'
        read_only_fields = [
            'status', 'signed_file', 'zoho_request_id', 'zoho_document_id', 'raw_response',
            'sent_at', 'viewed_at', 'signed_at', 'completed_at', 'decline_reason',
        ]

    def _get_file_url(self, obj, field_name):
        file_field = getattr(obj, field_name)
        if not file_field:
            return None
        url = file_field.url
        request = self.context.get('request')
        return request.build_absolute_uri(url) if request else url

    def get_source_file_url(self, obj):
        return self._get_file_url(obj, 'source_file')

    def get_signed_file_url(self, obj):
        return self._get_file_url(obj, 'signed_file')

    def update(self, instance, validated_data):
        if validated_data.get('source_file'):
            instance.reset_signature_state()
        return super().update(instance, validated_data)