# Odoo 19 local MCP
Development only. No production or Odoo.sh credentials. Community source is used; Enterprise is not bundled or verified.

From the repository root, in a dedicated development environment with Odoo dependencies installed:
```sh
python -m pip install -r tools/odoo_mcp/requirements.txt
codex mcp add odoo19-dev -- python "$(pwd)/tools/odoo_mcp/server.py"
codex mcp list
```
Restart Codex and invoke inspect_runtime and list_custom_modules. Use the same Python interpreter that has Odoo dependencies.

Tests are disabled by default. Enable only in an isolated disposable Linux environment with local PostgreSQL, a dedicated non-superuser CREATEDB role named odoo_mcp_test, and local authentication configured for that role. Do not use a production database server or install untrusted modules. Set ODOO_MCP_ALLOW_TESTS=1 in the MCP server environment only after verifying isolation. Tests create a random database and attempt cleanup. A timeout or interrupted process may leave a test database; inspect manually.

No arbitrary shell, remote SSH, production deployment or Enterprise access is provided. Runtime and integration tests must be executed before acceptance.
