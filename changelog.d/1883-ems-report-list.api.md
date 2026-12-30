Open **Admin → EMS diagnostic reports** in EOSdash to review or download reports
from scheduled and manual runs. Anyone with API access can list retained reports
at `GET /v1/energy-management/reports` and read them by ID. The list skips unreadable
reports and logs a warning with their IDs.
