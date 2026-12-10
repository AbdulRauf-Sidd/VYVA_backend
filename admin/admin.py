from markupsafe import Markup
from sqladmin import Admin, ModelView
from wtforms import SelectField
from wtforms.validators import InputRequired
from core.database import engine
from models import User, Medication
from models.authentication import CaretakerSession, CaretakerTempToken
from models.organization import Organization, OrganizationAgents, TwilioWhatsappTemplates, TemplateTypeEnum
from models.onboarding import OnboardingUser
from models.onboarding import OnboardingLogs
from models.symptom_checker import SymptomCheckerResponse
from models.user_check_ins import UserCheckin, ScheduledSession, CheckinLog
from admin.auth import AdminAuth
from core.config import settings
from models.medication import MedicationTime, MedicationLog
from models.user import Caretaker
from models.brain_coach import BrainCoachQuestions, BrainCoachResponses, QuestionTranslations
from models.prompt import Prompt
from models.eleven_labs_sessions import ElevenLabsSessions
from models.emergency_numbers import EmergencyNumber
from models.outbound_call_logs import OutboundCallLog
from models.doctor import Doctor
from models.whatsapp_messages import WhatsappMessage
from models.engagement import EngagementOutreach
from admin.manual_calls import ManualCallComposeView, ManualCallStatusView
from admin.manual_whatsapp import ManualWhatsappView, ManualWhatsappStatusView
from admin.template_import import TemplateImportView
from admin.engagement_status import EngagementStatusView
from admin.brain_coach import BrainCoachQuestionBankView, BrainCoachStatsView
from services.meta_templates import fetch_meta_templates
from services.meta_whatsapp_service import meta_language
import os

def setup_admin(app):
    admin = Admin(
        app,
        engine,
        authentication_backend=AdminAuth(
            secret_key=settings.SECRET_KEY
        ),
        templates_dir=os.path.join(os.path.dirname(__file__), "templates"),
    )

    class UserAdmin(ModelView, model=User):
        # History lists stay out of the form: each linked row is a submitted field, and the limit is 1000
        form_excluded_columns = [User.checkin_logs, User.medication_logs, User.symptom_checker_responses, User.brain_responses]
        column_list = [User.id, User.first_name, User.last_name, User.phone_number, User.email, User.is_active, User.engagement_outreach]
        column_searchable_list = [User.first_name, User.last_name, User.phone_number, User.email]

    class CaretakerAdmin(ModelView, model=Caretaker):
        column_list = [Caretaker.id, Caretaker.name, Caretaker.phone_number]
        column_searchable_list = [Caretaker.name, Caretaker.phone_number, Caretaker.email]

    class TwilioWhatsappTemplatesAdmin(ModelView, model=TwilioWhatsappTemplates):
        page_size = 50
        # "body" is not stored: list() reads it from Meta on each page load
        column_list = ["id", "name", "language", "template_type", "body", "template_id",
                       "meta_language", "organization_id", "is_active"]
        column_export_list = [c for c in column_list if c != "body"]
        column_formatters = {
            "body": lambda row, _: Markup('<div style="white-space: pre-wrap; width: 400px">{}</div>').format(row.body)
        }
        column_searchable_list = [
            TwilioWhatsappTemplates.name,
            TwilioWhatsappTemplates.template_type,
            TwilioWhatsappTemplates.language,
            TwilioWhatsappTemplates.template_id,
        ]
        # A dropdown, so a mistyped type cannot silently stop a message from being sent.
        # The blank first choice stops a row with an unrecognised type being re-saved as another one.
        form_overrides = {"template_type": SelectField}
        form_args = {
            "template_type": {
                "choices": [("", "Select a type")] + [(t.value, t.value) for t in TemplateTypeEnum],
                "validators": [InputRequired()],
            }
        }

        async def list(self, request):
            pagination = await super().list(request)
            try:
                bodies = {(t["name"], t["code"]): t["body"] for t in await fetch_meta_templates()}
                missing = "Not found in Meta"
            except RuntimeError as e:
                bodies, missing = {}, str(e)
            for row in pagination.rows:
                # the same language code the message would be sent with
                code = row.meta_language or meta_language(row.language)
                row.body = bodies.get((row.template_id, code), missing)
            return pagination

    class MedicationAdmin(ModelView, model=Medication):
        form_excluded_columns = [Medication.logs]
        column_list = [
            Medication.id,
            Medication.user_id,
            Medication.name,
            Medication.dosage,
            Medication.start_date,
            Medication.end_date,
            Medication.purpose,
            Medication.is_active,
            Medication.created_at,
        ]
        column_searchable_list = [Medication.name, Medication.purpose]

    class MedicationTimeAdmin(ModelView, model=MedicationTime):
        form_excluded_columns = [MedicationTime.logs]
        column_list = [
            MedicationTime.id,
            MedicationTime.medication_id,
            MedicationTime.time_of_day,
            MedicationTime.days_of_week,
            MedicationTime.created_at,
        ]
        column_searchable_list = [MedicationTime.notes]

    class OrganizationAdmin(ModelView, model=Organization):
        form_excluded_columns = [Organization.users, Organization.onboarding_users]
        column_list = "__all__"
        column_searchable_list = [Organization.name, Organization.country, Organization.sub_domain]

    class OrganizationAgentsAdmin(ModelView, model=OrganizationAgents):
        column_list = "__all__"
        column_searchable_list = [OrganizationAgents.name, OrganizationAgents.agent_id, OrganizationAgents.agent_type]

    class OnboardingUserAdmin(ModelView, model=OnboardingUser):
        column_list = [
            OnboardingUser.id,
            OnboardingUser.first_name,
            OnboardingUser.last_name,
            OnboardingUser.phone_number,
            OnboardingUser.onboarding_status,
            OnboardingUser.created_at,
        ]
        column_searchable_list = [
            OnboardingUser.first_name,
            OnboardingUser.last_name,
            OnboardingUser.phone_number,
            OnboardingUser.email,
        ]

    class OnboardingLogsAdmin(ModelView, model=OnboardingLogs):
        column_list = "__all__"
        column_searchable_list = [OnboardingLogs.call_id, OnboardingLogs.status, OnboardingLogs.summary]

    class SymptomCheckerResponseAdmin(ModelView, model=SymptomCheckerResponse):
        column_list = [
            SymptomCheckerResponse.id,
            SymptomCheckerResponse.user_id,
            SymptomCheckerResponse.conversation_id,
            SymptomCheckerResponse.symptoms,
            SymptomCheckerResponse.created_at,
        ]
        column_searchable_list = [
            SymptomCheckerResponse.conversation_id,
            SymptomCheckerResponse.full_name,
            SymptomCheckerResponse.symptoms,
        ]

    class BrainCoachQuestionsAdmin(ModelView, model=BrainCoachQuestions):
        column_list = "__all__"
        column_searchable_list = [BrainCoachQuestions.code, BrainCoachQuestions.category, BrainCoachQuestions.type]

    class QuestionTranslationsAdmin(ModelView, model=QuestionTranslations):
        column_list = "__all__"
        column_searchable_list = [QuestionTranslations.question_text, QuestionTranslations.theme, QuestionTranslations.language]

    class BrainCoachResponsesAdmin(ModelView, model=BrainCoachResponses):
        column_list = "__all__"
        column_searchable_list = [BrainCoachResponses.session_id, BrainCoachResponses.user_answer]

    class CareTakerTempTokenAdmin(ModelView, model=CaretakerTempToken):
        column_list = "__all__"
        column_searchable_list = [CaretakerTempToken.token]

    class CaretakerSessionAdmin(ModelView, model=CaretakerSession):
        column_list = "__all__"
        column_searchable_list = [CaretakerSession.session_id, CaretakerSession.ip_address, CaretakerSession.user_agent]

    class MedicationLogAdmin(ModelView, model=MedicationLog):
        column_list = "__all__"
        column_searchable_list = [MedicationLog.status, MedicationLog.notes]

    class UserCheckinAdmin(ModelView, model=UserCheckin):
        form_excluded_columns = [UserCheckin.scheduled_sessions, UserCheckin.checkin_logs]
        column_list = [
            UserCheckin.id,
            UserCheckin.user_id,
            UserCheckin.check_in_type,
            UserCheckin.check_in_frequency_days,
            UserCheckin.check_in_time,
            UserCheckin.is_active,
            UserCheckin.created_at,
        ]
        column_searchable_list = [UserCheckin.check_in_type]

    class UserCheckinLogAdmin(ModelView, model=CheckinLog):
        column_list = "__all__"
        column_searchable_list = [CheckinLog.status]

    class ScheduledSessionAdmin(ModelView, model=ScheduledSession):
        column_list = "__all__"
        column_searchable_list = [
            ScheduledSession.session_type,
            ScheduledSession.status,
            ScheduledSession.call_sid,
            ScheduledSession.task_id,
        ]

    class PromptAdmin(ModelView, model=Prompt):
        column_list = [
            Prompt.id,
            Prompt.name,
            Prompt.prompt_type,
            Prompt.organization_id,
            Prompt.organization_agent_id,
            Prompt.agent_type,
            Prompt.model,
            Prompt.is_active,
            Prompt.updated_at,
        ]
        form_columns = "__all__"
        column_searchable_list = [Prompt.name, Prompt.prompt_type, Prompt.agent_type, Prompt.model]

    class ElevenLabsSessionsAdmin(ModelView, model=ElevenLabsSessions):
        column_list = [
            ElevenLabsSessions.id,
            ElevenLabsSessions.conversation_id,
            ElevenLabsSessions.user_id,
            ElevenLabsSessions.agent_type,
            ElevenLabsSessions.status,
            ElevenLabsSessions.duration,
            ElevenLabsSessions.cost,
            ElevenLabsSessions.call_successful,
            ElevenLabsSessions.created,
        ]
        form_columns = "__all__"
        column_searchable_list = [
            ElevenLabsSessions.conversation_id,
            ElevenLabsSessions.agent_type,
            ElevenLabsSessions.status,
            ElevenLabsSessions.call_sid,
            ElevenLabsSessions.phone_number,
        ]

    class EmergencyNumberAdmin(ModelView, model=EmergencyNumber):
        column_list = [
            EmergencyNumber.id,
            EmergencyNumber.phone_number,
            EmergencyNumber.type,
            EmergencyNumber.organization_id,
            EmergencyNumber.created_at,
        ]
        form_columns = "__all__"
        column_searchable_list = [EmergencyNumber.phone_number, EmergencyNumber.type]

    class DoctorAdmin(ModelView, model=Doctor):
        column_list = [
            Doctor.id,
            Doctor.first_name,
            Doctor.last_name,
            Doctor.email,
            Doctor.phone,
            Doctor.organization_id,
            Doctor.user_id,
            Doctor.created_at,
        ]
        form_columns = "__all__"
        column_searchable_list = [Doctor.first_name, Doctor.last_name, Doctor.email, Doctor.phone]

    class OutboundCallLogAdmin(ModelView, model=OutboundCallLog):
        column_list = [
            OutboundCallLog.id,
            OutboundCallLog.agent_id,
            OutboundCallLog.phone_number,
            OutboundCallLog.success,
            OutboundCallLog.created_at,
        ]
        column_details_list = "__all__"
        column_searchable_list = [OutboundCallLog.agent_id, OutboundCallLog.phone_number]
        can_create = False
        can_edit = False
        can_delete = False


    class WhatsappMessageAdmin(ModelView, model=WhatsappMessage):
        column_list = [
            WhatsappMessage.id, WhatsappMessage.created_at, WhatsappMessage.direction, WhatsappMessage.phone_number,
            WhatsappMessage.user_id, WhatsappMessage.message_type, WhatsappMessage.template_name,
            WhatsappMessage.body, WhatsappMessage.status,
        ]
        column_details_list = "__all__"
        column_searchable_list = [WhatsappMessage.phone_number, WhatsappMessage.body, WhatsappMessage.template_name]
        column_sortable_list = [WhatsappMessage.id, WhatsappMessage.created_at]
        column_default_sort = [("created_at", True)]
        can_create = False
        can_edit = False
        can_delete = False

    class EngagementOutreachAdmin(ModelView, model=EngagementOutreach):
        column_list = [
            EngagementOutreach.id, EngagementOutreach.sent_at, EngagementOutreach.user_id, EngagementOutreach.flow,
            EngagementOutreach.step, EngagementOutreach.channel, EngagementOutreach.status, EngagementOutreach.outcome,
        ]
        column_details_list = "__all__"
        column_sortable_list = [EngagementOutreach.id, EngagementOutreach.sent_at]
        column_default_sort = [("sent_at", True)]
        column_searchable_list = [EngagementOutreach.flow, EngagementOutreach.step]
        can_create = False
        can_edit = False
        can_delete = False

    admin.add_view(UserAdmin)
    admin.add_view(CaretakerAdmin)
    admin.add_view(TwilioWhatsappTemplatesAdmin)
    admin.add_view(MedicationAdmin)
    admin.add_view(MedicationTimeAdmin)
    admin.add_view(MedicationLogAdmin)
    admin.add_view(OrganizationAdmin)
    admin.add_view(OrganizationAgentsAdmin)
    admin.add_view(OnboardingUserAdmin)
    admin.add_view(OnboardingLogsAdmin)
    admin.add_view(SymptomCheckerResponseAdmin)
    admin.add_view(BrainCoachQuestionsAdmin)
    admin.add_view(QuestionTranslationsAdmin)
    admin.add_view(BrainCoachResponsesAdmin)
    admin.add_view(CareTakerTempTokenAdmin)
    admin.add_view(CaretakerSessionAdmin)
    admin.add_view(UserCheckinAdmin)
    admin.add_view(UserCheckinLogAdmin)
    admin.add_view(ScheduledSessionAdmin)
    admin.add_view(PromptAdmin)
    admin.add_view(ElevenLabsSessionsAdmin)
    admin.add_view(EmergencyNumberAdmin)
    admin.add_view(OutboundCallLogAdmin)
    admin.add_view(WhatsappMessageAdmin)
    admin.add_view(EngagementOutreachAdmin)
    admin.add_view(DoctorAdmin)
    admin.add_view(ManualCallComposeView)
    admin.add_view(ManualCallStatusView)
    admin.add_view(ManualWhatsappView)
    admin.add_view(ManualWhatsappStatusView)
    admin.add_view(TemplateImportView)
    admin.add_view(EngagementStatusView)
    admin.add_view(BrainCoachQuestionBankView)
    admin.add_view(BrainCoachStatsView)
