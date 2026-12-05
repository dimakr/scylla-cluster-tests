# This program is free software; you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published by
# the Free Software Foundation; either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.
#
# See LICENSE for more details.
#
# Copyright (c) 2026 ScyllaDB

"""`wait_for_init_wrap` timeout handling.

Every caller passes `timeout` in seconds; the wrapper used to compare it against minutes,
so a 40-minute timeout became 40 hours and `NodeSetupTimeout` never fired.
"""

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import MagicMock

import pytest

from sdcm.cluster import NodeSetupTimeout, wait_for_init_wrap
from sdcm.sct_events import Severity
from sdcm.sct_events.base import max_severity, severity_limit_rules
from sdcm.sct_events.database import DatabaseLogEvent

NODE_SETUP_BLOCK_SEC = 20


class HangingSetupCluster:
    """Minimal cluster whose node setup hangs until released or `NODE_SETUP_BLOCK_SEC` passes."""

    parallel_startup = True
    log = logging.getLogger(__name__)

    def __init__(self):
        self.nodes = [MagicMock(name="node-1")]
        self.release = threading.Event()
        self.setup_started = threading.Event()

    def node_setup(self, node, **kwargs):
        self.setup_started.set()
        self.release.wait(NODE_SETUP_BLOCK_SEC)

    def node_startup(self, node, **kwargs):
        pass

    @wait_for_init_wrap
    def wait_for_init(self, node_list=None, verbose=False, timeout=None, check_node_health=True):
        pass


@pytest.fixture(name="cluster")
def cluster_fixture():
    """Cluster with a hung node setup, released on teardown so no thread outlives the test."""
    cluster = HangingSetupCluster()
    yield cluster
    cluster.release.set()


def test_wait_for_init_timeout_is_in_seconds(cluster, events_function_scope):
    """A hung node setup must raise NodeSetupTimeout once `timeout` seconds pass, not minutes."""
    start = time.perf_counter()
    with pytest.raises(NodeSetupTimeout, match=r"TIMEOUT \[2 s\]"):
        cluster.wait_for_init(node_list=cluster.nodes, timeout=2)

    assert time.perf_counter() - start < NODE_SETUP_BLOCK_SEC


def test_overlapping_setups_keep_configured_severity_limit(events_function_scope):
    """A configured severity limit must stay in force during and after cluster setups that overlap."""
    event = DatabaseLogEvent.OVERSIZED_ALLOCATION()
    event.dont_publish()
    first, second = HangingSetupCluster(), HangingSetupCluster()
    with (
        severity_limit_rules(["DatabaseLogEvent.OVERSIZED_ALLOCATION=WARNING"]),
        ThreadPoolExecutor(max_workers=2) as pool,
    ):
        first_init = pool.submit(first.wait_for_init, node_list=first.nodes)
        assert first.setup_started.wait(NODE_SETUP_BLOCK_SEC)
        second_init = pool.submit(second.wait_for_init, node_list=second.nodes)
        assert second.setup_started.wait(NODE_SETUP_BLOCK_SEC)
        assert max_severity(event) == Severity.WARNING
        first.release.set()
        first_init.result(timeout=NODE_SETUP_BLOCK_SEC)
        second.release.set()
        second_init.result(timeout=NODE_SETUP_BLOCK_SEC)

        assert max_severity(event) == Severity.WARNING
