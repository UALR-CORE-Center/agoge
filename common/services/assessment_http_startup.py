"""Install the fixed HTTP check runner on an instructor's Linux test VM."""

from pathlib import Path
import re

from common.constants.database import DbCollections
from . import assessment_http_runner


def assessment_http_image_record(db, image: str | None) -> dict:
    """Resolve the locally registered image behind a bare Agoge image ID."""
    if not isinstance(image, str) or not re.fullmatch(r'[a-z][a-z0-9-]{0,62}', image):
        return {}
    image_name = image.removeprefix('image-')
    record = db.get(DbCollections.IMAGE, doc_id=image_name)
    if not record and image_name != image:
        record = db.get(DbCollections.IMAGE, doc_id=image)
    return record or {}


def assessment_http_startup_script() -> str:
    runner = Path(assessment_http_runner.__file__).read_text(encoding='utf-8')
    return f"""#!/bin/bash
# BEGIN AGOGE HTTP ASSESSMENT TEST
if [ -x /usr/bin/python3 ] && command -v systemctl >/dev/null; then
  install -d -m 0755 /usr/local/lib/agoge-assessment-http-test
  cat > /usr/local/lib/agoge-assessment-http-test/runner.py <<'AGOGE_ASSESSMENT_RUNNER_PY'
{runner}
AGOGE_ASSESSMENT_RUNNER_PY
  chmod 0644 /usr/local/lib/agoge-assessment-http-test/runner.py
  cat > /etc/systemd/system/agoge-assessment-http-test.service <<'AGOGE_ASSESSMENT_RUNNER_UNIT'
[Unit]
Description=Agoge HTTP assessment test runner
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
ExecStart=/usr/bin/python3 -I /usr/local/lib/agoge-assessment-http-test/runner.py
DynamicUser=yes
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
RestrictAddressFamilies=AF_INET AF_UNIX
IPAddressDeny=any
IPAddressAllow=127.0.0.1/32 169.254.169.254/32
Restart=on-failure
RestartSec=5s

[Install]
WantedBy=multi-user.target
AGOGE_ASSESSMENT_RUNNER_UNIT
  systemctl daemon-reload && systemctl enable --now agoge-assessment-http-test.service || true
fi
# END AGOGE HTTP ASSESSMENT TEST
"""
