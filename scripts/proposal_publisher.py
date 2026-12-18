"""Identity used only to open internal, already constructed proposals."""

import os

NATIVE_BOT = 'github-actions[bot]'
APP_SLUG = 'airflow-management-proposal-pub'
APP_BOT = APP_SLUG + '[bot]'
APP_BOT_ID = 370902889


def managed_proposal(pr):
    actor = pr.get('user') or {}
    return actor.get('login') == NATIVE_BOT or (
        actor.get('login') == APP_BOT and actor.get('type') == 'Bot' and actor.get('id') == APP_BOT_ID
    )


def publication_token(repo, api):
    """Check the installation scope before changing a proposal branch."""
    if os.environ.get('PROPOSAL_APP_ENABLED') != 'true':
        return None
    token = os.environ.get('PROPOSAL_APP_TOKEN')
    if not token or os.environ.get('PROPOSAL_APP_SLUG') != APP_SLUG:
        raise ValueError('Expected the dedicated proposal publication App')
    scope = api('GET', 'installation/repositories?per_page=2', token=token)
    if scope.get('total_count') != 1 or [
        item['full_name'] for item in scope.get('repositories', [])
    ] != [repo]:
        raise ValueError('Proposal App token must cover only the manager repository')
    return token


def create_proposal(api, repo, payload, token):
    endpoint = f'repos/{repo}/pulls'
    if token is None:
        return api('POST', endpoint, payload)
    result = api('POST', endpoint, payload, token=token)
    actor = result.get('user') or {}
    if not managed_proposal(result) or actor.get('id') != APP_BOT_ID:
        raise ValueError('Unexpected authenticated proposal publisher')
    return result
