from django.utils import timezone
from rest_framework import serializers
from .models import (
    DocuSignOffer, JobApplicationDocument, SalaryAnnexure, SalaryAnnexureHistory,
    SalaryComponent, EmailLog, WhatsAppLog, OnboardingTask, OnboardingTaskList,
    DocumentEsignTask, OfferDocument, OfferLetterHistory,
)
from jobs.models import JobApplication
from decimal import Decimal, InvalidOperation
from .utils.pdf_maker import (
    calculate_salary_annexure_from_ctc,
    compute_offer_compensation,
    allocate_fbp_components,
    normalize_custom_annexure_notes,
    resolve_annexure_notes,
    resolve_grade_from_ctc,
    normalize_pf_mode,
    validate_pf_mode_for_ctc,
)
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

class SalaryAnnexureSerializer(serializers.ModelSerializer):
    candidate_id = serializers.UUIDField(write_only=True)
    annexure_id = serializers.UUIDField(source="id", read_only=True)
    bonus_rate = serializers.CharField(write_only=True, required=False, allow_null=True, allow_blank=True)
    custom_bonus_rate = serializers.CharField(write_only=True, required=False, allow_null=True, allow_blank=True)
    bonus_rate_percent = serializers.CharField(write_only=True, required=False, allow_null=True, allow_blank=True)
    components = SalaryComponentSerializer(many=True, required=False)
    effective_notes = serializers.SerializerMethodField(read_only=True)
    portal_url = serializers.SerializerMethodField(read_only=True)

    class Meta:
        model = SalaryAnnexure
        fields = [
            "annexure_id","job_application","designation","department","grade","pf_mode",
            "bonus_rate","custom_bonus_rate","bonus_rate_percent","variable_bonus_rate","is_custom_bonus_rate","effective_from","gross_monthly",
            "ctc_annual","net_monthly","notes","custom_annexure_notes","effective_notes","status","revision_count",
            "candidate_portal_token","candidate_portal_sent_at","candidate_responded_at","portal_url","rejection_reason",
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
            "effective_notes",
            "portal_url",
            "candidate_portal_token",
            "candidate_portal_sent_at",
            "candidate_responded_at",
            "status",
            "reviewed_by",
            "revision_count",
            "created_at",
            "updated_at",
        ]
        extra_kwargs = {
            # CTC-only path (frontend minimal payload) computes these; they are not required on create
            "gross_monthly": {"required": False},
            "net_monthly": {"required": False},
            "basic_da": {"required": False},
            "basket_allowances": {"required": False},
        }

    def validate(self, attrs):
        ctc_val = attrs.get("ctc_annual")
        if ctc_val is None and self.instance is not None:
            ctc_val = getattr(self.instance, "ctc_annual", None)
        pf_mode_val = attrs.get("pf_mode")
        if pf_mode_val is None and self.instance is not None:
            pf_mode_val = getattr(self.instance, "pf_mode", None)
        try:
            validate_pf_mode_for_ctc(ctc_val, pf_mode=pf_mode_val)
        except ValueError as exc:
            raise serializers.ValidationError({"pf_mode": str(exc)})
        return attrs

    def validate_custom_annexure_notes(self, value):
        try:
            return normalize_custom_annexure_notes(value)
        except ValueError as exc:
            raise serializers.ValidationError(str(exc))

    def get_effective_notes(self, obj):
        return {
            "salary_annexure": resolve_annexure_notes(obj, variant="salary_annexure"),
            "offer": resolve_annexure_notes(obj, variant="offer"),
        }

    def get_portal_url(self, obj):
        token = getattr(obj, "candidate_portal_token", None)
        if not token:
            return None
        from .utils.send_annexure import build_candidate_annexure_portal_url
        return build_candidate_annexure_portal_url(token)

    def create(self, validated_data):
        job_app_id = validated_data.pop("candidate_id")
        components = validated_data.pop("components", [])
        job_app = JobApplication.objects.filter(id=job_app_id).first()
        if not job_app:
            raise serializers.ValidationError(
                f"Job Application with id '{job_app_id}' doesn't exist."
            )

        if not validated_data.get("department"):
            dept_name = ""
            try:
                dept_name = job_app.job.department.name or ""
            except Exception:
                pass
            if not dept_name:
                try:
                    dept_name = job_app.job.mrf.department.name or ""
                except Exception:
                    pass
            if dept_name:
                validated_data["department"] = dept_name

        # normalize & reconcile all salary math fields before persisting
        reconciled = _reconcile_salary_annexure_fields(validated_data)
        validated_data.update(reconciled)

        # ctc_monthly & bonus rate override fields are computed/input-only (not on model)
        validated_data.pop("ctc_monthly", None)
        b_rate = validated_data.pop("bonus_rate", None)
        cb_rate = validated_data.pop("custom_bonus_rate", None)
        bp_rate = validated_data.pop("bonus_rate_percent", None)
        if not validated_data.get("variable_bonus_rate"):
            passed_bonus = next(
                (str(v).strip() for v in (cb_rate, bp_rate, b_rate) if v is not None and str(v).strip() != ""),
                None,
            )
            if passed_bonus is not None:
                validated_data["variable_bonus_rate"] = passed_bonus
        if "is_custom_bonus_rate" not in validated_data and cb_rate is not None and str(cb_rate).strip() != "":
            validated_data["is_custom_bonus_rate"] = True

        if not validated_data.get("grade") and validated_data.get("ctc_annual") is not None:
            validated_data["grade"] = resolve_grade_from_ctc(validated_data["ctc_annual"])
        if validated_data.get("pf_mode"):
            validated_data["pf_mode"] = normalize_pf_mode(validated_data["pf_mode"])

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
        app_status = (getattr(getattr(instance, "job_application", None), "status", None) or "").strip().lower()
        if app_status in ("joined", "terminated_bgv", "terminated_misconduct", "terminated_other"):
            raise serializers.ValidationError(
                "Salary annexure cannot be updated after the candidate has joined."
            )

        reopened_from_approved = False
        if instance.status == "approved":
            reopened_from_approved = True
        elif instance.status not in ("draft", "rejected", "sent"):
            raise serializers.ValidationError(
                "Only draft, sent, rejected, or pre-joining approved annexure can be updated."
            )
        
        components = validated_data.pop("components", None)

        # normalize & reconcile all salary math fields (CTC-only path + stale payload fixup)
        reconciled = _reconcile_salary_annexure_fields(validated_data)
        validated_data.update(reconciled)

        # ctc_monthly & bonus rate override fields are computed/input-only (not on model)
        validated_data.pop("ctc_monthly", None)
        b_rate = validated_data.pop("bonus_rate", None)
        cb_rate = validated_data.pop("custom_bonus_rate", None)
        bp_rate = validated_data.pop("bonus_rate_percent", None)
        passed_bonus = next(
            (str(v).strip() for v in (cb_rate, bp_rate, b_rate) if v is not None and str(v).strip() != ""),
            None,
        )
        if passed_bonus is not None and not validated_data.get("variable_bonus_rate"):
            validated_data["variable_bonus_rate"] = passed_bonus
        if "is_custom_bonus_rate" not in validated_data and cb_rate is not None and str(cb_rate).strip() != "":
            validated_data["is_custom_bonus_rate"] = True

        # update annexure fields
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        if "grade" not in validated_data and "ctc_annual" in validated_data and getattr(instance, "ctc_annual", None) is not None:
            instance.grade = resolve_grade_from_ctc(instance.ctc_annual)
        elif not getattr(instance, "grade", None) and getattr(instance, "ctc_annual", None) is not None:
            instance.grade = resolve_grade_from_ctc(instance.ctc_annual)

        if reopened_from_approved:
            instance.status = "draft"
            instance.reviewed_by = None
            instance.candidate_responded_at = None
            instance.rejection_reason = None
            instance.revision_count = (getattr(instance, "revision_count", 0) or 0) + 1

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

class OfferLetterHistorySerializer(serializers.ModelSerializer):
    performed_by_name = serializers.SerializerMethodField()

    class Meta:
        model = OfferLetterHistory
        fields = [
            "id",
            "version",
            "action",
            "performed_by",
            "performed_by_name",
            "remarks",
            "snapshot",
            "created_at",
        ]
        read_only_fields = fields

    def get_performed_by_name(self, obj):
        return obj.performed_by.name if obj.performed_by else None


class OfferDocumentSerializer(serializers.ModelSerializer):
    candidate_name = serializers.CharField(source="application.candidate_name", read_only=True)
    signed_file_url = serializers.SerializerMethodField()
    history = OfferLetterHistorySerializer(many=True, read_only=True)

    class Meta:
        model = OfferDocument
        fields = [
            "id",
            "application",
            "candidate_name",
            "version",
            "is_latest",
            "status",
            "zoho_document_id",
            "offer_fields",
            "notes",
            "signed_file",
            "signed_file_url",
            "sent_at",
            "signed_at",
            "completed_at",
            "created_by",
            "updated_by",
            "created_at",
            "updated_at",
            "history",
        ]
        read_only_fields = [
            "id",
            "application",
            "zoho_document_id",
            "signed_file",
            "sent_at",
            "signed_at",
            "completed_at",
            "created_by",
            "updated_by",
            "created_at",
            "updated_at",
        ]

    def get_signed_file_url(self, obj):
        file_field = getattr(obj, "signed_file", None)
        if not file_field:
            return None
        try:
            url = file_field.url
            request = self.context.get("request")
            return request.build_absolute_uri(url) if request else url
        except Exception:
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

    def create(self, validated_data):
        if validated_data.get('source_file'):
            from .utils.zoho_sign import mark_manual_esign_upload_meta

            validated_data['status'] = 'ready'
            validated_data.setdefault('generated_at', timezone.now())
            validated_data['source_meta'] = mark_manual_esign_upload_meta(
                override_meta=validated_data.get('source_meta'),
            )
        return super().create(validated_data)

    def update(self, instance, validated_data):
        if validated_data.get('source_file'):
            from .utils.zoho_sign import mark_manual_esign_upload_meta

            instance.reset_signature_state()
            validated_data.setdefault('generated_at', timezone.now())
            validated_data['source_meta'] = mark_manual_esign_upload_meta(
                instance.source_meta,
                validated_data.get('source_meta'),
            )
        return super().update(instance, validated_data)


def _reconcile_salary_annexure_fields(payload):
    """Reconcile derived salary fields to enforce invariants (Basic + FBP = Gross,
    A + B = C, C + D = E = CTC, deductions/net-pay). Used by serializer/views
    for Zoho prefill, PDF rendering, and fixing stale DB rows.
    Supports CTC-only computation (exact Param Gupta 35.5L) or manual fixup."""
    if not payload:
        return {}
    fbp_component_keys = (
        "hra",
        "medical_allowance",
        "leave_travel_allowance",
        "telephone_internet_allowance",
        "books_periodicals",
        "uniform_allowance",
        "driver_salary",
        "car_maintenance",
        "meals_allowance",
        "special_allowance",
        "children_education_allowance",
        "conveyance_allowance",
    )
    employer_keys = (
        "employer_pf",
        "employer_esic",
        "employer_insurance",
        "employer_variable_component",
        "employer_gratuity",
    )
    employee_keys = ("employee_pf", "employee_pt", "employee_esic")
    salary_keys = (
        "ctc_annual",
        "basic_da",
        "basket_allowances",
        "gross_monthly",
        "employer_total",
        "employee_total",
        "net_monthly",
        *fbp_component_keys,
        *employer_keys,
        *employee_keys,
    )
    salary_key_set = set(salary_keys)
    data = {}
    for k, v in payload.items():
        if k not in salary_key_set:
            data[k] = v
            continue
        if v is None:
            continue
        if isinstance(v, (int, float, str, Decimal)):
            try:
                data[k] = Decimal(str(v))
            except (InvalidOperation, ValueError, TypeError):
                data[k] = v
        else:
            data[k] = v
    # Only reconcile salary math if salary fields were supplied (avoid zeroing partial PATCHes)
    if not any(k in data for k in salary_keys):
        return data

    # CTC-only path (used by GenerateSalaryAnnexureV2API)
    if "ctc_annual" in data and not any(
        k in data for k in ["basic_da", "gross_monthly", "net_monthly"]
    ):
        calc = calculate_salary_annexure_from_ctc(
            int(data["ctc_annual"]),
            grade=data.get("grade") or "auto",
            designation=data.get("designation"),
            department=data.get("department"),
            pf_mode=data.get("pf_mode"),
            bonus_rate=data.get("bonus_rate"),
            custom_bonus_rate=data.get("custom_bonus_rate"),
            bonus_rate_percent=data.get("bonus_rate_percent"),
        )
        for k, v in calc.items():
            if k in salary_key_set and k != "ctc_monthly":  # never return ctc_monthly (not on model)
                data[k] = Decimal(str(v))
        data.pop("ctc_monthly", None)
        return data

    # Reconcile unbalanced/stale payload (used by PDF/Zoho and test)
    basic = data.get("basic_da", Decimal("0"))
    comp_sum = sum((data.get(k, Decimal("0")) for k in fbp_component_keys), Decimal("0"))
    stored_basket = data.get("basket_allowances", Decimal("0"))
    if comp_sum > 0:
        basket = comp_sum
    elif stored_basket > 0:
        basket = stored_basket
    else:
        basket = max(Decimal("0"), data.get("gross_monthly", Decimal("0")) - basic)
    data["basket_allowances"] = basket.quantize(Decimal("1"))

    if basic > 0 or basket > 0:
        gross = (basic + basket).quantize(Decimal("1"))
    else:
        gross = data.get("gross_monthly", Decimal("0")).quantize(Decimal("1"))
    data["gross_monthly"] = gross

    if data.get("hra", Decimal("0")) == 0 and basket > 0:
        fbp = allocate_fbp_components(basic, basket)
        for k, v in fbp.items():
            if k not in data or data.get(k, Decimal("0")) == 0:
                data[k] = Decimal(str(v))

    # Employer totals: always recompute from components when components are given
    if any(k in data for k in employer_keys):
        emp_total = sum((data.get(k, Decimal("0")) for k in employer_keys), Decimal("0"))
    else:
        emp_total = data.get("employer_total", Decimal("0"))
    emp_total = emp_total.quantize(Decimal("1"))
    data["employer_total"] = emp_total

    # Employee totals: always recompute from components when components are given
    if any(k in data for k in employee_keys):
        ee_total = sum((data.get(k, Decimal("0")) for k in employee_keys), Decimal("0"))
    else:
        ee_total = data.get("employee_total", Decimal("0"))
    ee_total = ee_total.quantize(Decimal("1"))
    data["employee_total"] = ee_total

    data["net_monthly"] = (gross - ee_total).quantize(Decimal("1"))
    data["ctc_annual"] = ((gross + emp_total) * Decimal("12")).quantize(Decimal("1"))
    return data