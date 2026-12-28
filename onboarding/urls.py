from django.urls import path,include
from rest_framework.routers import DefaultRouter
from .views import (
    UploadJobApplicationDocumentAPI, UpdatestatusAPI, SendApprovalNoteAPIView,
    CandidateInterviewSummaryAPIView, SalaryAnnexureHistoryViewSet, SalaryAnnexureViewSet,
    ReviewJobApplicationDocumentsAPI, SendForOfferLetterEmailAPI, SendForSalaryAnnexureEmailAPI,
    DownloadJobApplicationDocumentsView, DownloadAllDocumentsAPIView, ApplicationDocumentSectionsAPI, DownloadApprovalNoteAPIView, RevertOfferAPIView,
    EmailLogViewSet, WhatsAppLogViewSet,
    ResolveEscalationAPI, AssignBuddyAPI, CompleteSurveyAPI, ScheduleD45CallAPI, ScheduleD90CallAPI,
    SearchTeamsUsersAPI, InitiateOnboardingAPI, RevertRejectionAPI, GetSurveyStructureAPI, SurveyStructureManagerAPI,
    GetManageEngineSitesAPI, GetManageEngineAssetsAPI, GetManageEngineDepartmentsAPI, GetManageEngineDesignationsAPI,
    OnboardingTaskViewSet, OnboardingTaskListViewSet, OnboardingJourneyAPI, DocumentEsignTaskViewSet,
    DownloadSurveyAPI, BulkSurveyDataAPI, ManageEngineRequestersAPI, VerifyD5DocumentAPI,
    DownloadInterviewFeedbackPDFAPIView,
    # [V2 WORKFLOW] Auto-generation and preview APIs
    GenerateSalaryAnnexureV2API, GenerateOfferLetterV2API,
    PreviewSalaryAnnexureV2PDFAPI, PreviewOfferLetterV2PDFAPI,
    SendStatutoryEsignV2API, PreviewStatutoryDocumentV2PDFAPI,
    CalculateAnnexureFromCTCApi,
    CandidateAnnexurePortalAPI, CandidateAnnexurePortalPDFAPI, CandidateAnnexureDecisionAPI,
    OfferLetterDraftAPI, OfferDocumentViewSet,
)
from .utils.opensign import opensign_webhook
from .utils.zoho_sign import zoho_sign_webhook
from .views import send_offer_letter_view, bulk_send_offers, docusign_webhook

router = DefaultRouter()
router.register(r"salary-annexures", SalaryAnnexureViewSet, basename="salary-annexure")
router.register(r"salary-annexure-history", SalaryAnnexureHistoryViewSet, basename="salary-annexure-history")
router.register(r"offer-letters", OfferDocumentViewSet, basename="offer-letters")
router.register(r"email-logs", EmailLogViewSet, basename="email-logs")
router.register(r"whatsapp-logs", WhatsAppLogViewSet, basename="whatsapp-logs")
router.register(r"task-lists", OnboardingTaskListViewSet, basename="onboarding-task-lists")
router.register(r"tasks", OnboardingTaskViewSet, basename="onboarding-tasks")
router.register(r"esign-docs", DocumentEsignTaskViewSet, basename="esign-docs")

urlpatterns = [
    path("application/<str:id>/update-status/",UpdatestatusAPI.as_view(),name="update-application-status"),
    path("application/<str:id>/revert-rejection/",RevertRejectionAPI.as_view(),name="revert-rejection-status"),
    # path('create-candidate/', CreateCandidateAPIView.as_view(), name='create-candidate'),
    # path('create-job/', JobCreateAPIView.as_view(), name='create-job'),
    path('application/<str:id>/documents/upload/',UploadJobApplicationDocumentAPI.as_view(),name='upload-documents'),
    path('application/<str:id>/documents/review/',ReviewJobApplicationDocumentsAPI.as_view(),name='review-documents'),
    path('application/<str:id>/documents/sections/',ApplicationDocumentSectionsAPI.as_view(),name='application-document-sections'),
    path('application/<str:id>/documents/sections/download/',DownloadAllDocumentsAPIView.as_view(),name='download-sections-documents'),
    path('application/<str:id>/documents/download-all/',DownloadAllDocumentsAPIView.as_view(),name='download-all-documents'),
    path("application/<str:id>/documents/download/",DownloadJobApplicationDocumentsView.as_view(),name="download-documents"),
    path("approval-note/<str:id>/download/", DownloadApprovalNoteAPIView.as_view(), name="download-approval-note"),
    path("interview-feedback/<uuid:feedback_id>/download-pdf/", DownloadInterviewFeedbackPDFAPIView.as_view(), name="download-interview-feedback-pdf"),
    path("send-approval-note/", SendApprovalNoteAPIView.as_view(),name="send-approval-note"),
    path("candidates/<uuid:candidate_id>/interview-summary/",CandidateInterviewSummaryAPIView.as_view(),name="candidate-interview-summary"),
    # path('opensign/webhook/',opensign_webhook,name="opensign-webhook"),
    path('zohosign/webhook/',zoho_sign_webhook,name="zohosign-webhook"),
    path('send-for-offer-letter/<str:id>/',SendForOfferLetterEmailAPI.as_view(),name='send-for-offer-letter'),
    path('application/<str:id>/offer/revert/',RevertOfferAPIView.as_view(),name='revert-offer'),
    path('send-for-salary-annexure/<str:id>/',SendForSalaryAnnexureEmailAPI.as_view(),name='send-for-salary-annexure'),
    # [V2 WORKFLOW] Auto-generation and preview routes
    path('application/<str:id>/generate-salary-annexure/', GenerateSalaryAnnexureV2API.as_view(), name='generate-salary-annexure-v2'),
    path('application/<str:id>/generate-offer-letter/', GenerateOfferLetterV2API.as_view(), name='generate-offer-letter-v2'),
    path('application/<str:id>/offer-letter/draft/', OfferLetterDraftAPI.as_view(), name='offer-letter-draft'),
    path('application/calculate-annexure/', CalculateAnnexureFromCTCApi.as_view(), name='calculate-annexure-from-ctc'),
    path('candidate-annexure/<str:token>/', CandidateAnnexurePortalAPI.as_view(), name='candidate-annexure-portal'),
    path('candidate-annexure/<str:token>/pdf/', CandidateAnnexurePortalPDFAPI.as_view(), name='candidate-annexure-portal-pdf'),
    path('candidate-annexure/<str:token>/decision/', CandidateAnnexureDecisionAPI.as_view(), name='candidate-annexure-decision'),
    path('application/<str:id>/salary-annexure/preview/', PreviewSalaryAnnexureV2PDFAPI.as_view(), name='preview-salary-annexure-v2'),
    path('application/<str:id>/offer-letter/preview/', PreviewOfferLetterV2PDFAPI.as_view(), name='preview-offer-letter-v2'),
    path('application/<str:id>/send-statutory-esign/', SendStatutoryEsignV2API.as_view(), name='send-statutory-esign-v2'),
    path('application/<str:id>/statutory-esign/<str:doc_type>/preview/', PreviewStatutoryDocumentV2PDFAPI.as_view(), name='preview-statutory-esign-v2'),
    path('application/<str:id>/initiate-onboarding/', InitiateOnboardingAPI.as_view(), name='initiate-onboarding'),
    path('application/<str:id>/resolve-escalation/', ResolveEscalationAPI.as_view(), name='resolve-escalation'),
    path('application/<str:id>/assign-buddy/', AssignBuddyAPI.as_view(), name='assign-buddy'),
    path('application/<str:id>/survey-completed/', CompleteSurveyAPI.as_view(), name='survey-completed'),
    path('application/<str:id>/survey-structure/', GetSurveyStructureAPI.as_view(), name='survey-structure'),
    path('application/<str:id>/survey-download/', DownloadSurveyAPI.as_view(), name='survey-download'),
    path('survey-structure/manage/', SurveyStructureManagerAPI.as_view(), name='survey-structure-manage'),
    path('survey-data/bulk/', BulkSurveyDataAPI.as_view(), name='survey-data-bulk'),
    path('application/<str:id>/d45-scheduled/', ScheduleD45CallAPI.as_view(), name='d45-scheduled'),
    path('application/<str:id>/d90-scheduled/', ScheduleD90CallAPI.as_view(), name='d90-scheduled'),
    path('application/<str:id>/journey/', OnboardingJourneyAPI.as_view(), name='onboarding-journey'),
    path('application/<str:id>/verify-d5-documents/', VerifyD5DocumentAPI.as_view(), name='verify-d5-documents'),
    path('teams/users/search/', SearchTeamsUsersAPI.as_view(), name='search-teams-users'),
    # path('manage-engine/sites/', GetManageEngineSitesAPI.as_view(), name='manage-engine-sites'),
    path('manage-engine/assets/', GetManageEngineAssetsAPI.as_view(), name='manage-engine-assets'),
    # path('manage-engine/departments/', GetManageEngineDepartmentsAPI.as_view(), name='manage-engine-departments'),
    # path('manage-engine/designations/', GetManageEngineDesignationsAPI.as_view(), name='manage-engine-designations'),
    path('manage-engine/requesters/', ManageEngineRequestersAPI.as_view(), name='manage-engine-requesters'),
    path("", include(router.urls)),
    # path("send-offer/<uuid:application_id>/", send_offer_letter_view),
    # path("bulk-send-offers/", bulk_send_offers),
    # path("docusign/webhook/", docusign_webhook)
]
