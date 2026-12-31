"""Settings, all from environment variables (set in the agent's Kubernetes manifest)."""
import os

AGENT_ID = os.environ.get("AGENT_ID", "")                       # catalogue id, e.g. user-story-agent
# The XSUAA role that lets a user open this agent: "role" of the agent in GrowActiveSaaS srv/agents.json,
# e.g. Y_User_Story_Agent. Set in the agent's SaaS manifest. Not set = nobody gets in (multi mode).
AGENT_ROLE = os.environ.get("AGENT_ROLE", "")
TENANT_MODE = os.environ.get("TENANT_MODE", "single")           # single (default: s4pc lift-and-shift) | multi (SaaS manifests set it)

XSUAA_BINDING = os.environ.get("XSUAA_BINDING", "growactive-xsuaa")
SM_BINDING = os.environ.get("SM_BINDING", "growactive-sm")
PROVIDER_HDI_BINDING = os.environ.get("PROVIDER_HDI_BINDING", "growactive-provider-hdi")

# single mode only: the one HDI container, as today (file with the binding JSON)
SINGLE_HDI_FILE = os.environ.get("HDI_CREDENTIALS_FILE", "/etc/hdi/credentials")

ROLE_PATTERN = r"Y_[A-Za-z0-9_]{1,60}"   # same rule as srv/catalog.js
TENANT_ADMIN_ROLE = "SaaS_TenantAdmin"     # = TENANT_ADMIN in srv/catalog.js
