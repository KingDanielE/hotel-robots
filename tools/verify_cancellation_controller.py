"""Exercise cancellation recovery against an isolated supplied VC-200 server."""

import json
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.agent.runner import HeuristicAgentModel
from app.dispatch import GuestDeliveryRequest
from app.domain.constants import JobSource, JobState
from app.lifts import LiftClient
from app.operations.runtime import create_runtime


def free_port():
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        return listener.getsockname()[1]


def main():
    port = free_port()
    base = f'http://127.0.0.1:{port}'
    process = subprocess.Popen([sys.executable, '-u', str(ROOT / 'atlantic-lift' / 'server.py'),
        '--port', str(port)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    runtime = None
    try:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            try:
                with urlopen(base + '/health', timeout=.5) as response:
                    if json.load(response)['ok']:
                        break
            except OSError:
                time.sleep(.05)
        else:
            raise AssertionError('isolated lift server did not become ready')
        runtime = create_runtime(agent_model=HeuristicAgentModel(),
            lift_clients={lift_id: LiftClient(lift_id, base_url=base)
                for lift_id in ('1', '2')})
        dispatch = runtime.dispatch.dispatch_guest_delivery(GuestDeliveryRequest(
            source=JobSource.CHAT, room='304', item_text='sealed towels'))
        robot = runtime.robot_service.get(dispatch.robot_id)
        robot.physical_level = robot.active_map_level = 4
        robot.nearest_waypoint = 'ELEV_WAIT'
        runtime.operations._sync_robot_from_simulator(dispatch.robot_id)
        result = runtime.operations.cancel_job(dispatch.job_id, reason='guest cancelled')
        recovery_id = result['recovery']['recovery_id']
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            recovery = runtime.state.cancellation_recoveries[recovery_id]
            if recovery.phase in {'awaiting_cargo', 'manual_required'}:
                break
            time.sleep(.1)
        else:
            raise AssertionError(f'recovery timed out in phase {recovery.phase}')
        assert recovery.phase == 'awaiting_cargo', recovery.failure_reason
        assert (robot.physical_level, robot.active_map_level, robot.nearest_waypoint) == (1, 1, 'DOCK')
        assert robot.laden and runtime.state.jobs[dispatch.job_id].state == JobState.FAILED
        assert not runtime.state.active_lift_reservations()
        assert runtime.state.robots[dispatch.robot_id].current_job_id == recovery.recovery_job_id
        print(json.dumps({'result': 'passed', 'phase': recovery.phase,
            'target': recovery.target_point, 'level': robot.physical_level,
            'cargo_retained': robot.laden, 'original_job': dispatch.job_id,
            'recovery_job': recovery.recovery_job_id}))
    finally:
        if runtime:
            runtime.operations.close()
        process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=3)


if __name__ == '__main__':
    main()
