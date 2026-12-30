"""Settings, all from environment variables (set in the agent's Kubernetes manifest)."""
import os

AGENT_ID = os.environ.get("AGENT_ID", "")                       # catalogue id, e.g. user-story-agent
TENANT_MODE = os.environ.get("TENANT_MODE", "single")           # single (default: s4pc lift-and-shift) | multi (SaaS manifests set it)

XSUAA_BINDING = os.environ.get("XSUAA_BINDING", "growactive-xsuaa")
SM_BINDING = os.environ.get("SM_BINDING", "growactive-sm")
PROVIDER_HDI_BINDING = os.environ.get("PROVIDER_HDI_BINDING", "growactive-provider-hdi")

# single mode only: the one HDI container, as today (file with the binding JSON)
SINGLE_HDI_FILE = os.environ.get("HDI_CREDENTIALS_FILE", "/etc/hdi/credentials")


def role_of(agent_id: str) -> str:
    """Same rule as srv/catalog.js: user-story-agent -> Agent_user_story_agent"""
    return "Agent_" + "".join(c if c.isalnum() else "_" for c in agent_id)
