"""Exercise real VC-200 HTTP services in isolated fresh processes; no model cost.

Run from a checkout: python tools/verify_live_flows.py
Writes observed results to logs/acceptance/live-flows.json. Does not patch vendor code.
"""
from pathlib import Path
import json
import os
import socket
import subprocess
import sys
import time
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tests.e2e.harness import Phase9Harness
from app.lifts import LiftClient


def scenario(name):
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    env = dict(os.environ, ATLANTIC_LIFT_HOST='127.0.0.1', ATLANTIC_LIFT_PORT=str(port), ATLANTIC_LIFT_SEED='7')
    env.pop('ATLANTIC_LIFT_VERBOSE', None)
    process = subprocess.Popen([sys.executable, str(ROOT / 'atlantic-lift/server.py')], cwd=ROOT, env=env,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    harness = None
    started = time.monotonic()
    record = {'scenario': name, 'passed': False}
    try:
        client = LiftClient('1', base_url=f'http://127.0.0.1:{port}', request_timeout_s=.3)
        deadline = time.monotonic() + 10
        while True:
            try:
                client.health()
                break
            except Exception:
                if time.monotonic() > deadline:
                    raise RuntimeError('controller did not start')
                time.sleep(.1)
        harness = Phase9Harness(lift_base_url=client.base_url)
        harness.pms_service.requests = []
        created = harness.create_delivery()
        job_id, robot_id = created['job_id'], created['robot_id']
        harness.post('/operations/v1/time/advance', {'seconds': 1})
        if name != 'towels_304':
            harness.wait_for(lambda s: any(r['inside_lift'] for r in s['robots'] if r['robot_id'] == robot_id),
                             timeout_s=220, message='robot aboard real lift')
            before = time.monotonic()
            if name == 'robot_fault_in_car':
                harness.post(f'/operations/v1/robots/{robot_id}/fail-current-job', {'reason': 'acceptance: robot stuck inside car'})
            else:
                harness.post('/operations/v1/lifts/1/out-of-service', {'seconds': 300})
            record['fault_response_s'] = round(time.monotonic() - before, 3)
            harness.wait_for(lambda s: any(j['job_id'] == job_id and j['state'] == 'with_human' for j in s['jobs']), timeout_s=10)
        else:
            def arrived(snapshot):
                job = next(j for j in snapshot['jobs'] if j['job_id'] == job_id)
                if job['state'] in ('with_human', 'failed'):
                    raise AssertionError(f"delivery interrupted: {job['failure_reason']}")
                return job['state'] == 'at_door' and (job['workflow'] or {}).get('status') == 'completed'
            harness.wait_for(arrived,
                             timeout_s=240, message='towels at room 304')
            harness.post(f'/operations/v1/jobs/{job_id}/complete', {'completion': 'guest_received'})
        snapshot = harness.get('/operations/v1/snapshot')
        record['job'] = next(j for j in snapshot['jobs'] if j['job_id'] == job_id)
        record['robot'] = next(r for r in snapshot['robots'] if r['robot_id'] == robot_id)
        record['reservations'] = snapshot['lift_reservations']
        record['handoffs'] = snapshot['handoffs']
        record['lift'] = client.snapshot().to_dict()
        record['invariant_errors'] = snapshot['health']['invariant_errors']
        assert not record['invariant_errors'], record['invariant_errors']
        if name == 'towels_304':
            assert record['job']['state'] == 'done'
            assert record['robot']['level'] == 4 and record['robot']['active_map_level'] == 4
            assert not record['robot']['inside_lift']
            assert not any(r['active'] for r in record['reservations'])
            assert record['lift']['mode_state'] == 0 and record['lift']['control_enabled'] == 0
        else:
            assert record['fault_response_s'] < 2
            assert record['job']['state'] == 'with_human'
            assert record['robot']['inside_lift'] and record['robot']['laden']
            assert any(r['active'] for r in record['reservations'])
            assert {'housekeeping', 'maintenance'} <= {h['team'] for h in record['handoffs']}
        record['passed'] = True
    except Exception as exc:
        record['error'] = f'{type(exc).__name__}: {exc}'
    finally:
        if harness:
            harness.close()
        process.terminate()
        process.wait(timeout=10)
    record['elapsed_s'] = round(time.monotonic() - started, 3)
    return record


def main():
    results = []
    output = ROOT / 'logs/acceptance/live-flows.json'
    output.parent.mkdir(parents=True, exist_ok=True)
    for name in ('towels_304', 'robot_fault_in_car', 'lift_out_of_service_in_car'):
        print(f'Starting {name}', flush=True)
        result = scenario(name)
        results.append(result)
        output.write_text(json.dumps({'checked_at': datetime.now(timezone.utc).isoformat(), 'agent': 'offline-heuristic-test-only', 'controller': 'supplied VC-200 over HTTP; fresh seed 7 process per scenario', 'results': results}, indent=2), encoding='utf-8')
        print(json.dumps({k: result[k] for k in ('scenario', 'passed', 'elapsed_s', 'error') if k in result}), flush=True)
    return 0 if all(r['passed'] for r in results) else 1


if __name__ == '__main__':
    sys.exit(main())
