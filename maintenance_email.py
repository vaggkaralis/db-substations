import mimetypes
import os
import re
import subprocess
import tempfile
import webbrowser
from datetime import datetime
from email import policy
from email.message import EmailMessage
from email.utils import format_datetime
from pathlib import Path


PHOTO_EXTENSIONS = {
    ".bmp",
    ".gif",
    ".heic",
    ".heif",
    ".jpeg",
    ".jpg",
    ".png",
    ".tif",
    ".tiff",
    ".webp",
}
EMAIL_ADDRESS_PATTERN = re.compile(
    r"(?<![A-Z0-9._%+\-])([A-Z0-9._%+\-]+@[A-Z0-9.\-]+\.[A-Z]{2,})(?![A-Z0-9.\-])",
    re.IGNORECASE,
)


def normalize_email_recipients(raw_values):
    recipients = []
    seen = set()
    for raw_value in raw_values or []:
        for match in EMAIL_ADDRESS_PATTERN.finditer(str(raw_value or "")):
            address = match.group(1).strip()
            normalized = address.casefold()
            if normalized in seen:
                continue
            seen.add(normalized)
            recipients.append(address)
    return recipients


def automatic_report_date(available_dates, today=None):
    dates = list(dict.fromkeys(available_dates or []))
    if not dates:
        return None
    today = today or datetime.now().strftime("%Y-%m-%d")
    if len(dates) == 1:
        return dates[0]
    return today if today in dates else None


def format_maintenance_date_range(date_values):
    parsed_dates = []
    for value in date_values or []:
        try:
            parsed_dates.append(datetime.strptime(str(value)[:10], "%Y-%m-%d"))
        except ValueError:
            continue
    parsed_dates = sorted(set(parsed_dates))
    if not parsed_dates:
        return ", ".join(str(value) for value in (date_values or []))
    if len(parsed_dates) == 1:
        return parsed_dates[0].strftime("%d/%m/%Y")

    first, last = parsed_dates[0], parsed_dates[-1]
    if first.year == last.year and first.month == last.month:
        return f"{first.day}-{last.strftime('%d/%m/%Y')}"
    if first.year == last.year:
        return f"{first.strftime('%d/%m')}-{last.strftime('%d/%m/%Y')}"
    return f"{first.strftime('%d/%m/%Y')}-{last.strftime('%d/%m/%Y')}"


def greeting_for_time(created_at=None):
    created_at = created_at or datetime.now().astimezone()
    if created_at.hour < 12 or (created_at.hour == 12 and created_at.minute == 0):
        return "Καλημέρα,"
    return "Καλησπέρα,"


def add_email_greeting(body, created_at=None):
    return f"{greeting_for_time(created_at)}\n\n{str(body or '').strip()}"


def _unique_existing_paths(paths):
    result = []
    seen = set()
    for path in paths or []:
        if not path:
            continue
        absolute_path = os.path.abspath(os.path.expanduser(str(path)))
        if not os.path.isfile(absolute_path):
            continue
        normalized = os.path.normcase(absolute_path)
        if normalized in seen:
            continue
        seen.add(normalized)
        result.append(absolute_path)
    return result


def collect_maintenance_photo_attachments(conn, maintenance_id):
    cursor = conn.cursor()
    cursor.execute(
        """
        SELECT instance_folder, media_folder, reports_folder
        FROM maintenance_storage_paths
        WHERE maintenance_id = ?
        ORDER BY id
        """,
        (maintenance_id,),
    )
    roots = []
    excluded_roots = []
    for row in cursor.fetchall() or []:
        instance_folder = (
            row[0] if isinstance(row, (tuple, list)) else row["instance_folder"]
        )
        media_folder = row[1] if isinstance(row, (tuple, list)) else row["media_folder"]
        reports_folder = (
            row[2] if isinstance(row, (tuple, list)) else row["reports_folder"]
        )
        roots.extend((instance_folder, media_folder))
        if reports_folder:
            excluded_roots.append(os.path.abspath(str(reports_folder)))

    cursor.execute(
        "SELECT onedrive_media_folder_link FROM maintenance WHERE id = ?",
        (maintenance_id,),
    )
    maintenance_row = cursor.fetchone()
    if maintenance_row:
        roots.append(
            maintenance_row[0]
            if isinstance(maintenance_row, (tuple, list))
            else maintenance_row["onedrive_media_folder_link"]
        )

    normalized_excluded_roots = [
        os.path.normcase(os.path.normpath(path)) for path in excluded_roots
    ]
    photo_paths = []
    for root in _unique_existing_directory_paths(roots):
        for directory, child_directories, files in os.walk(root):
            if _is_within_any_root(directory, normalized_excluded_roots):
                child_directories[:] = []
                continue
            child_directories[:] = [
                child
                for child in child_directories
                if not _is_within_any_root(
                    os.path.join(directory, child), normalized_excluded_roots
                )
            ]
            for file_name in files:
                if Path(file_name).suffix.lower() in PHOTO_EXTENSIONS:
                    photo_paths.append(os.path.join(directory, file_name))
    return _unique_existing_paths(photo_paths)


def _unique_existing_directory_paths(paths):
    result = []
    seen = set()
    for path in paths or []:
        if not path:
            continue
        absolute_path = os.path.abspath(os.path.expanduser(str(path)))
        if not os.path.isdir(absolute_path):
            continue
        normalized = os.path.normcase(os.path.normpath(absolute_path))
        if normalized in seen:
            continue
        seen.add(normalized)
        result.append(absolute_path)
    return result


def _is_within_any_root(path, normalized_roots):
    normalized_path = os.path.normcase(os.path.normpath(os.path.abspath(path)))
    for root in normalized_roots:
        try:
            if os.path.commonpath((normalized_path, root)) == root:
                return True
        except ValueError:
            continue
    return False


def create_eml_draft(
    recipients,
    subject,
    body,
    attachment_paths,
    *,
    created_at=None,
):
    created_at = created_at or datetime.now().astimezone()
    draft = EmailMessage(policy=policy.default)
    normalized_recipients = normalize_email_recipients(recipients)
    draft["To"] = ", ".join(normalized_recipients)
    draft["Subject"] = str(subject or "")
    draft["Date"] = format_datetime(created_at)
    draft["X-Unsent"] = "1"
    draft.set_content(
        add_email_greeting(body, created_at), subtype="plain", charset="utf-8"
    )

    for attachment_path in _unique_existing_paths(attachment_paths):
        file_name = os.path.basename(attachment_path)
        guessed_type, _ = mimetypes.guess_type(file_name)
        main_type, sub_type = (
            guessed_type.split("/", 1)
            if guessed_type
            else ("application", "octet-stream")
        )
        with open(attachment_path, "rb") as attachment_file:
            draft.add_attachment(
                attachment_file.read(),
                maintype=main_type,
                subtype=sub_type,
                filename=file_name,
            )

    with tempfile.NamedTemporaryFile(
        mode="wb",
        prefix="maintenance_email_",
        suffix=".eml",
        delete=False,
    ) as draft_file:
        draft_file.write(draft.as_bytes(policy=policy.default))
        return draft_file.name


def open_email_draft(path):
    platform = sys_platform()
    if platform == "win32":
        os.startfile(path)
    elif platform == "darwin":
        subprocess.Popen(["open", path])
    else:
        webbrowser.open(Path(path).resolve().as_uri())


def sys_platform():
    import sys

    return sys.platform
