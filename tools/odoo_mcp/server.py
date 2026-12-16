"""Local stdio MCP for isolated Odoo development. No arbitrary shell."""
import os
import re
import subprocess
import sys
from pathlib import Path
from mcp.server.fastmcp import FastMCP

mcp = FastMCP("odoo19-dev")
ROOT = Path(__file__).resolve().parents[2]
PYTHON = sys.executable

def run(args, timeout=60):
    try:
        p = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, timeout=timeout)
        return {"exit_code": p.returncode, "stdout": p.stdout[-24000:], "stderr": p.stderr[-24000:]}
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"error": str(exc)}

@mcp.tool()
def inspect_runtime() -> dict:
    """Inspect local Python, PostgreSQL client, and Odoo source."""
    return {"python": run([PYTHON, "--version"]), "postgres_client": run(["psql", "--version"]),
            "odoo": run([PYTHON, str(ROOT / "odoo-bin"), "--version"]),
            "custom_addons": (ROOT / "custom_addons").is_dir()}

@mcp.tool()
def list_custom_modules() -> list[str]:
    """List custom modules containing manifests."""
    return sorted(p.parent.name for p in (ROOT / "custom_addons").glob("*/__manifest__.py"))

@mcp.tool()
def test_module(module: str) -> dict:
    """Install and test one custom module in a fresh isolated local database."""
    if not re.fullmatch(r"[a-z][a-z0-9_]*", module) or module not in list_custom_modules():
        return {"error": "Unknown custom module"}
    if os.environ.get("ODOO_MCP_ALLOW_TESTS") != "1":
        return {"error": "Tests disabled; configure a dedicated local PostgreSQL role first"}
    import uuid
    db = "mcp_test_" + uuid.uuid4().hex
    env = {k:v for k,v in os.environ.items() if k in ("PATH","HOME","LANG","LC_ALL","SYSTEMROOT")}
    env["PGHOST"] = "/var/run/postgresql"
    role = os.environ.get("ODOO_MCP_DB_ROLE", "odoo_mcp_test")
    if not re.fullmatch(r"odoo_mcp_test", role):
        return {"error": "Dedicated role required"}
    env["PGUSER"] = role
    def local(args, timeout):
        try:
            p = subprocess.run(args, cwd=ROOT, env=env, capture_output=True, text=True, timeout=timeout)
            return {"exit_code":p.returncode,"stdout":p.stdout[-24000:],"stderr":p.stderr[-24000:]}
        except (OSError, subprocess.TimeoutExpired) as exc:
            return {"error":str(exc)}
    created = local(["createdb", "--", db], 30)
    if created.get("exit_code") != 0:
        return created
    try:
        result = local([PYTHON, str(ROOT/"odoo-bin"), "-c", "/dev/null", "--db_host=/var/run/postgresql",
                        "--db_user="+role, "-d", db, "--db-filter=^"+db+"$",
                        "--addons-path="+str(ROOT/"addons")+","+str(ROOT/"custom_addons"),
                        "-i", module, "--test-enable", "--stop-after-init", "--no-http", "--workers=0"], 1800)
    finally:
        cleanup = local(["dropdb", "--", db], 60)
    return {"test":result,"cleanup":cleanup}

if __name__ == "__main__":
    mcp.run(transport="stdio")
