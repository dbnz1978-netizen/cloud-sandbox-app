from pathlib import Path
import json
import os
import sys

forbidden = {"GITHUB_TOKEN", "GH_TOKEN", "BROWSER_PROFILE_ENCRYPTION_KEY", "SITE_HANDLER_API_KEY", "CRAZYROUTER_API_KEY"}
leaked = sorted(name for name in forbidden if os.environ.get(name))
if leaked:
    raise RuntimeError("Host credentials reached the test task: " + ", ".join(leaked))

artifacts = Path(os.environ["CLOUD_TASK_ARTIFACTS"])
artifacts.mkdir(parents=True, exist_ok=True)
report = {
    "status": "success",
    "python": sys.version.split()[0],
    "host_credentials_passed_to_task": False,
    "repository": os.environ.get("GITHUB_REPOSITORY"),
}
(artifacts / "setup-e2e.json").write_text(
    json.dumps(report, ensure_ascii=False, indent=2),
    encoding="utf-8",
)
print("SETUP_E2E_TASK=SUCCESS")