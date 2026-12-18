"""Shared test configuration.

Anything a test can reach that belongs to the real user gets redirected here,
rather than relying on every individual test to remember to patch it.
"""

import os

import pytest

from riva_agent.digest.runlog import RUN_LOG_DIR_ENV_VAR


@pytest.fixture(autouse=True, scope="session")
def _isolate_digest_run_log(tmp_path_factory):
    """Keep the digest run log out of the real data directory.

    A test that forgets to patch ``record_run`` would otherwise append fabricated
    runs to ``~/.riva/logs/digest-runs.jsonl``, and `riva digest doctor` would
    then present them as history. That happened once; this makes it impossible.
    """
    log_dir = tmp_path_factory.mktemp("digest-runs")
    previous = os.environ.get(RUN_LOG_DIR_ENV_VAR)
    os.environ[RUN_LOG_DIR_ENV_VAR] = str(log_dir)

    yield

    if previous is None:
        os.environ.pop(RUN_LOG_DIR_ENV_VAR, None)
    else:
        os.environ[RUN_LOG_DIR_ENV_VAR] = previous
