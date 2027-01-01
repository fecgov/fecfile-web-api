import re
from rest_framework.exceptions import ValidationError
from .shared import is_valid_committee_id
from ..models import CommitteeAccount, Membership
from fecfiler import settings
import redis
import json
import structlog
from fecfiler.shared.utilities import query_fec_api_single
from django.contrib.sessions.models import Session
from django.utils import timezone
from fecfiler.contacts.shared_models import CandidateOffice

logger = structlog.getLogger(__name__)


COMMITTEE_DATA_REDIS_KEY = "COMMITTEE_DATA"
if settings.FLAG__COMMITTEE_DATA_SOURCE == "MOCKED":
    redis_instance = redis.Redis.from_url(settings.MOCK_OPENFEC_REDIS_URL)
else:
    redis_instance = None


PRODUCTION_PAC_COMMITTEE_TYPES = ["O", "U", "D", "N", "Q", "V", "W"]
PRODUCTION_QUALIFIED_COMMITTEES = ["Q", "W", "Y"]


def check_user_email_matches_committee_email(user_email, committee_emails):
    """
    Check if the provided email matches any of the committee emails.

    Args:
        user_email (str): The email to be checked.
        committee_emails (str): A string containing a list of committee emails separated
        by commas or semicolons.

    Returns:
        True if the user email matches a commmittee email and False otherwise.
    """
    if user_email and committee_emails:
        committee_emails_lowercase = committee_emails.lower()
        committee_emails_list = re.split(r"[;,]", committee_emails_lowercase)
        if user_email.lower() in committee_emails_list:
            return True
    return False


def raise_if_cannot_create_committee_account(committee_id, user):
    user_email = user.email
    try:
        committee_emails = get_committee_emails(committee_id)
    except Exception as e:
        raise ValidationError(
            "Call to retrieve form 1 committee emails failed: " + str(e)
        )
    if not committee_emails:
        raise ValidationError("No form 1 found for committee")

    if not check_user_email_matches_committee_email(user_email, committee_emails):
        raise ValidationError("User email does not match committee email")

    existing_account = CommitteeAccount.objects.filter(committee_id=committee_id).first()
    if existing_account:
        raise ValidationError("Committee account already exists")


def create_committee_account(committee_id, user):
    raise_if_cannot_create_committee_account(committee_id, user)

    account = CommitteeAccount.objects.create(committee_id=committee_id)
    Membership.objects.create(
        committee_account=account,
        user=user,
        role=Membership.CommitteeRole.COMMITTEE_ADMINISTRATOR,
    )

    logger.info(
        f"User {user.email} successfully created committee account {committee_id}"
    )

    return account


def delete_committee_account(committee_id):
    try:
        committee_account = CommitteeAccount.objects.filter(
            committee_id=committee_id
        ).first()
        if committee_account is None:
            logger.error(f"Committee account with ID {committee_id} does not exist.")
            return
        # because of how we've set up our cascade deletes, deleting the account
        # will also delete all associated reports, transactions and contacts
        committee_account.hard_delete()
        logger.info(f"Committee account with ID {committee_id} has been deleted.")
    except Exception as e:
        logger.error(f"An error occurred while deleting the committee account: {e}")


def disable_committee_account(committee_id):
    committee_account = CommitteeAccount.objects.get(committee_id=committee_id)
    committee_account.disable()
    logger.info(f"Committee account with ID {committee_id} has been disabled.")


def logout_committee_sessions(committee_id):
    active_sessions = Session.objects.filter(expire_date__gte=timezone.now())
    sessions_to_delete = []

    for session in active_sessions:
        data = session.get_decoded()
        if data.get("committee_id") == committee_id:
            sessions_to_delete.append(session.pk)

    Session.objects.filter(pk__in=sessions_to_delete).delete()
    logger.info(f"""
        Successfully logged out {len(sessions_to_delete)} users from {committee_id}
        """)


def enable_committee_account(committee_id):
    try:
        committee_account = CommitteeAccount.objects.get(committee_id=committee_id)
        committee_account.enable()
        logger.info(f"Committee account with ID {committee_id} has been enabled.")
    except CommitteeAccount.DoesNotExist:
        logger.error(f"Committee account with ID {committee_id} does not exist.")
    except Exception as e:
        logger.error(f"An error occurred while enabling the committee account: {e}")


def get_committee_emails(committee_id):
    if not is_valid_committee_id(committee_id):
        raise ValueError(f"Invalid committee id: {committee_id}")

    match settings.FLAG__COMMITTEE_DATA_SOURCE:
        case "PRODUCTION":
            emails = get_production_committee_emails(committee_id)
        case "TEST":
            emails = get_test_committee_emails(committee_id)
        case "MOCKED":
            emails = get_mocked_committee_emails(committee_id)
    return emails


def get_committee_account_data(committee_id):
    if not is_valid_committee_id(committee_id):
        raise ValueError(f"Invalid committee id: {committee_id}")

    match settings.FLAG__COMMITTEE_DATA_SOURCE:
        case "PRODUCTION":
            committee = get_production_committee_data(committee_id)
        case "TEST":
            committee = get_test_committee_data(committee_id)
        case "MOCKED":
            committee = get_mocked_committee_data(committee_id)
    return committee


"""
Production FEC
"""


def get_production_committee_emails(committee_id):
    """
    First query the raw endpoint,
    if no raw data is available, query the processed endpoint
    """
    committee_data = get_raw_committee_data(committee_id)

    if committee_data is None:
        committee_data = get_processed_committee_data(committee_id)

    return committee_data.get("email", None) if committee_data else None


def get_production_committee_data(committee_id):
    """
    First query the processed endpoint,
    if no processed data is available, query the raw endpoint
    """
    # first try processed endpoint
    committee_data = get_processed_committee_data(committee_id)

    if committee_data is None:
        # if no processed data, try raw endpoint
        committee_data = get_raw_committee_data(committee_id)
    else:
        augment_processed_committee_data(committee_data)

    return committee_data


def get_eligible_report_types_processed(committee_data: dict):
    fallback_reports = ["F99"]
    if committee_data is None:
        logger.error(
            "Tried to retrieve eligible report types from invalid committee data"
        )
        return fallback_reports

    committee_type = committee_data.get("committee_type")
    if committee_type is None:
        logger.error("committee_type not found in processed committee data")
        return fallback_reports

    committee_designation = committee_data.get("designation")
    if committee_designation is None:
        logger.error("designation not found in processed committee data")
        return fallback_reports

    eligible_reports_dict = {
        "AH": ["F3", "F6", "F99"],
        "AS": ["F3", "F6", "F99"],
        "PH": ["F3", "F6", "F99"],
        "PS": ["F3", "F6", "F99"],
        "JH": ["F3", "F6", "F99"],
        "JS": ["F3", "F6", "F99"],
        "BN": ["F3X", "F24", "F1M", "F99"],
        "BO": ["F3X", "F24", "F1M", "F99"],
        "BQ": ["F3X", "F24", "F1M", "F99"],
        "BU": ["F3X", "F24", "F1M", "F99"],
        "BV": ["F3X", "F24", "F1M", "F99"],
        "BW": ["F3X", "F24", "F1M", "F99"],
        "DN": ["F3X", "F24", "F1M", "F99"],
        "DQ": ["F3X", "F24", "F1M", "F99"],
        "JN": ["F3X", "F24", "F1M", "F99"],
        "JQ": ["F3X", "F24", "F1M", "F99"],
        "JX": ["F3X", "F24", "F1M", "F99"],
        "JY": ["F3X", "F24", "F1M", "F99"],
        "UD": ["F3X", "F24", "F1M", "F99"],
        "UN": ["F3X", "F24", "F1M", "F99"],
        "UO": ["F3X", "F24", "F1M", "F99"],
        "UQ": ["F3X", "F24", "F1M", "F99"],
        "UU": ["F3X", "F24", "F1M", "F99"],
        "UV": ["F3X", "F24", "F1M", "F99"],
        "UW": ["F3X", "F24", "F1M", "F99"],
        "UX": ["F3X", "F24", "F1M", "F99"],
        "UY": ["F3X", "F24", "F1M", "F99"],
    }

    committee_key = str(committee_designation) + str(committee_type)
    eligible_reports = eligible_reports_dict.get(committee_key, None)

    if eligible_reports is None:
        logger.error(
            f"Failed to find eligible reports for processed committee "
            f"{committee_data.get('committee_id')}: {committee_key}"
        )
        return fallback_reports

    return eligible_reports


def get_processed_committee_data(committee_id):
    params = {
        "api_key": settings.PRODUCTION_OPEN_FEC_API_KEY,
        "committee_id": committee_id,
    }
    committee_data = query_fec_api_single(
        f"{settings.PRODUCTION_OPEN_FEC_API}committee/{committee_id}/", params
    )
    return committee_data


def augment_processed_committee_data(committee_data: dict):
    if committee_data:
        # Committee Type Label
        committee_data["committee_type_label"] = committee_data.get(
            "committee_type_full", None
        )

        # PAC/PTY
        committee_data["isPTY"] = is_production_efo_pty(committee_data)
        committee_data["isPAC"] = is_production_efo_pac(committee_data)

        # Qualified
        committee_data["qualified"] = (
            committee_data.get("committee_type") in PRODUCTION_QUALIFIED_COMMITTEES
        )

        committee_data["eligible_report_types"] = get_eligible_report_types_processed(
            committee_data
        )

        add_candidate_office_state_if_needed(committee_data)

    return committee_data


def add_candidate_office_state_if_needed(committee_data: dict):
    if committee_data and "F3" in committee_data["eligible_report_types"]:
        committee_id = committee_data.get("committee_id", None)
        params = {
            "api_key": settings.PRODUCTION_OPEN_FEC_API_KEY,
            "committee_id": committee_id,
        }
        candidate = query_fec_api_single(
            f"{settings.PRODUCTION_OPEN_FEC_API}committee/{committee_id}/candidates/",
            params,
        )
        if candidate:
            committee_data["candidate_office"] = candidate.get("office", None)
            committee_data["candidate_state"] = candidate.get("state", None)
            committee_data["candidate_district"] = candidate.get("district", None)
        else:
            logger.error(
                f"Failed to retrieve candidate data for committee {committee_id}"
            )


def get_eligible_report_types_raw(committee_data: dict):
    if committee_data is None:
        logger.error(
            "Tried to retrieve eligible report types from invalid committee data"
        )
        return ["F99"]

    committee_type = committee_data.get("committee_type")
    if committee_type is None:
        logger.error("committee_type not found in raw committee data")

    match (committee_type):
        case "C" | "D" | "E" | "F" | "G" | "H":
            return ["F3X", "F24", "F1M", "F99"]

        case "A" | "B":
            candidate_office = committee_data.get("candidate_office")
            if candidate_office is None:
                logger.error("candidate_office not found in raw committee data")

            if candidate_office in ["H", "S"]:
                return ["F3", "F6", "F99"]
            else:
                return ["F99"]

        case _:
            return ["F99"]


def get_raw_committee_data(committee_id):
    params = {
        "api_key": settings.PRODUCTION_OPEN_FEC_API_KEY,
        "committee_id": committee_id,
    }
    committee_data = query_fec_api_single(
        f"{settings.PRODUCTION_OPEN_FEC_API}efile/form1/", params
    )

    if committee_data:
        """For now we're just using the same logic as alpha"""
        committee_data["isPTY"] = True
        committee_data["isPAC"] = True

        # Committee type label
        committee_data["committee_type_label"] = get_prod_committee_type_label(
            committee_id,
            committee_data.get("committee_type"),
            committee_data.get("candidate_office"),
        )
        # Qualified
        committee_data["qualified"] = False

        # Filing Frequency
        committee_data["filing_frequency"] = "Q"

        committee_data = convert_raw_to_processed(committee_data)
        committee_data["eligible_report_types"] = get_eligible_report_types_raw(
            committee_data
        )

    return committee_data


def is_production_efo_pty(committee_data):
    designation = committee_data.get("designation", None)
    committee_type = committee_data.get("committee_type", None)
    return designation is not None and (committee_type == "Y" or committee_type == "X")


def is_production_efo_pac(committee_data):
    designation = committee_data.get("designation", None)
    committee_type = committee_data.get("committee_type", None)
    return committee_type in PRODUCTION_PAC_COMMITTEE_TYPES or (
        committee_type == "X" and designation == "U"
    )


"""
Test FEC
"""


def get_committee_from_test_fec(committee_id):
    """
    Retrieves committee data from test efo using the fec API.
    """
    params = {
        "api_key": settings.STAGE_OPEN_FEC_API_KEY,
        "committee_id": committee_id,
    }
    endpoint = f"{settings.STAGE_OPEN_FEC_API}efile/test-form1/"
    committee_data = query_fec_api_single(endpoint, params)
    return committee_data if committee_data is not None else None


def get_test_committee_emails(committee_id):
    committee = get_committee_from_test_fec(committee_id)
    return committee.get("email", "") if committee else ""


def get_test_committee_data(committee_id):
    """
    Retrieves committee data from test efo using the fec API.
    Derives committee_type_label, isPTY, isPAC, qualified, filing_frequency,
    and maps some fields to their names as prod has them
    """
    committee_data = get_committee_from_test_fec(committee_id)
    if committee_data:

        # PAC/PTY
        committee_data["isPTY"] = is_test_efo_pty(committee_data)
        committee_data["isPAC"] = not committee_data["isPTY"]

        # Committee type label
        committee_data["committee_type_label"] = get_test_committee_type_label(
            committee_id,
            committee_data.get("committee_type"),
            committee_data.get("candidate_office"),
        )

        # Qualified
        committee_data["qualified"] = True

        # Filing Frequency
        committee_data["filing_frequency"] = "Q"

        committee_data = convert_raw_to_processed(committee_data)
        committee_data["eligible_report_types"] = get_eligible_report_types_raw(
            committee_data
        )

    return committee_data


def is_test_efo_pty(committee_data):
    return committee_data.get("committee_type") == "D"


def get_test_committee_type_label(committee_id, committee_type, candidate_office):
    office_sought = get_committee_office_sought(committee_id, candidate_office)
    match committee_type:
        case "A":
            return f"{office_sought} - PRINCIPAL CAMPAIGN COMMITTEE"
        case "B":
            return f"{office_sought} - AUTHORIZED"
        case "D":
            return "PARTY - QUALIFIED - UNAUTHORIZED"
        case _:
            return "PAC - QUALIFIED - UNAUTHORIZED"


def get_prod_committee_type_label(committee_id, committee_type, candidate_office):
    office_sought = get_committee_office_sought(committee_id, candidate_office)
    match committee_type:
        case "A":
            return f"{office_sought} - PRINCIPAL CAMPAIGN COMMITTEE"
        case "B":
            return f"{office_sought} - AUTHORIZED"
        case "C":
            return "SINGLE CANDIDATE INDEPENDENT EXPENDITURE - UNAUTHORIZED"
        case "D":
            return "PARTY - NONQUALIFIED - UNAUTHORIZED"
        case "E" | "F":
            return "PAC - NONQUALIFIED - UNAUTHORIZED"
        case "G":
            return "SUPER PAC - NONQUALIFIED - UNAUTHORIZED"
        case "H":
            return "HYBRID PAC - NONQUALIFIED - UNAUTHORIZED"
        case "I":
            return f"{office_sought} - JOINT FUNDRAISING COMMITTEE"
        case "J":
            return "PAC - NONQUALIFIED - JOINT FUNDRAISING COMMITTEE"
    logger.error(f"Failed to map committee_type {committee_type} \
            to label in committee header for committee_id {committee_id}.")
    return "NOT YET AVAILABLE"


def get_committee_office_sought(committee_id, candidate_office):
    match candidate_office:
        case CandidateOffice.HOUSE:
            return "HOUSE"
        case CandidateOffice.SENATE:
            return "SENATE"
        case CandidateOffice.PRESIDENTIAL:
            return "PRESIDENTIAL"
    logger.error(f"Failed to map candidate_office {candidate_office} \
         to office sought in committee header for committee_id {committee_id}.")
    return ""


"""
Mock
"""


def get_mocked_committee_emails(committee_id):
    committee = get_mocked_committee_data(committee_id)
    return committee.get("email", "") if committee else ""


def get_mocked_committee_data(committee_id):
    if redis_instance:
        committee_data = redis_instance.get(COMMITTEE_DATA_REDIS_KEY) or ""
        committees = json.loads(committee_data) or []
        committee = next(
            (
                committee
                for committee in committees
                if committee.get("committee_id") == committee_id
            ),
            None,
        )

        if committee is not None:
            if committee.get("counts_as_processed"):
                committee["eligible_report_types"] = get_eligible_report_types_processed(
                    committee
                )
            else:
                committee["eligible_report_types"] = get_eligible_report_types_raw(
                    committee
                )

        return committee


"""
Shared
"""


def convert_raw_to_processed(committee_data):
    """
    Converts field names used in raw endpoint to ones used in processed endpoint
    """

    # map some fields to their names as prod has them
    committee_data["name"] = committee_data.get("committee_name", None)
    committee_data["treasurer_name_1"] = committee_data.get("treasurer_first_name", None)
    committee_data["treasurer_name_2"] = committee_data.get("treasurer_last_name", None)
    committee_data["treasurer_name_middle"] = committee_data.get(
        "treasurer_middle_name", None
    )
    committee_data["treasurer_street_1"] = committee_data.get("treasurer_str1", None)
    committee_data["treasurer_street_2"] = committee_data.get("treasurer_str2", None)
    committee_data["street_1"] = committee_data.get("committee_str1", None)
    committee_data["street_2"] = committee_data.get("committee_str2", None)
    committee_data["city"] = committee_data.get("committee_city", None)
    committee_data["state"] = committee_data.get("committee_state", None)
    committee_data["zip"] = committee_data.get("committee_zip", None)
    committee_data["candidate_state"] = committee_data.get("election_state", None)
    committee_data["candidate_district"] = committee_data.get("candidate_district", None)

    return committee_data
