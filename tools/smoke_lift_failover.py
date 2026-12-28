#!/usr/bin/env python3
"""Exercise two-car routing against a separately launched lift controller."""

import argparse
import json
from pathlib import Path
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.agent.runner import HeuristicAgentModel
from app.dispatch import GuestDeliveryRequest
from app.domain.constants import JobSource
from app.lifts import LiftClient
from app.operations.runtime import create_runtime
from app.orchestrator import LiftRideRequest
from app.pms.mock_service import MockPmsService


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base-url', required=True,
        help='isolated controller URL; this check temporarily faults Elevator 1')
    parser.add_argument('--deadline-s', type=float, default=240)
    args = parser.parse_args()
    if args.base_url.rstrip('/') == 'http://127.0.0.1:8420':
        parser.error('use a separate controller port, not the default operations controller')
    clients = {lift_id: LiftClient(lift_id, base_url=args.base_url, request_timeout_s=.5)
        for lift_id in ('1', '2')}
    with tempfile.TemporaryDirectory() as directory:
        runtime = create_runtime(database_path=str(Path(directory) / 'smoke.sqlite3'),
            lift_clients=clients, agent_model=HeuristicAgentModel(),
            pms_service=MockPmsService(requests=[]))
        faulted = False
        try:
            clients['1'].take_out_of_service(max(600, args.deadline_s + 30))
            faulted = True
            created = runtime.dispatch.dispatch_guest_delivery(GuestDeliveryRequest(
                source=JobSource.CHAT, room='101', item_text='sealed toothbrush kit'))
            deadline = time.monotonic() + args.deadline_s
            def check_deadline():
                if time.monotonic() >= deadline:
                    raise TimeoutError('isolated failover smoke exceeded controller deadline')
            result = runtime.lift_orchestrator.run_ride(LiftRideRequest(
                job_id=created.job_id, robot_id=created.robot_id, lift_id='1',
                pickup_floor=0, destination_floor=1, destination_level=2,
                final_destination='101'), check_running=check_deadline)
            payload = {'success': result.success, 'selected_lift': result.lift_id,
                'job_state': runtime.state.jobs[created.job_id].state.value,
                'reservation_active': any(item.active for item in runtime.state.lift_reservations.values()),
                'handoffs': len(runtime.state.handoffs),
                'robot_selected_lift': runtime.robot_service.get(created.robot_id).selected_lift_id}
            print(json.dumps(payload, indent=2))
            if not result.success or result.lift_id != '2' or payload['reservation_active'] or payload['handoffs']:
                raise SystemExit(1)
        finally:
            if faulted:
                clients['1'].restore()
            runtime.operations.close()


if __name__ == '__main__':
    main()
