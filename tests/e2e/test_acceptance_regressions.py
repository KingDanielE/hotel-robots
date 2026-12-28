"""Shift sequences that cross component boundaries; no paid provider calls."""
import time
import unittest

from app.dispatch import GuestDeliveryRequest, LogisticsRequest
from app.domain.constants import JobSource, JobState, Team
from tests.e2e.harness import Phase9Harness


class AcceptanceRegressions(unittest.TestCase):
    def setUp(self):
        self.h = Phase9Harness()
        if 'seed' not in self._testMethodName and 'pms_http' not in self._testMethodName:
            self.h.pms_service.requests = []

    def tearDown(self):
        self.h.close()

    def await_job(self, job_id, state="at_door"):
        return self.h.wait_for(lambda s: next((j for j in s["jobs"] if j["job_id"] == job_id and j["state"] == state), None))

    def test_complete_every_accepted_seed_request_and_replay(self):
        self.h.post('/operations/v1/time/advance', {'seconds': 960})
        for request_id in ('req_2001', 'req_2006'):
            job = self.h.job_for_pms(request_id)
            self.await_job(job['job_id'])
            self.h.post(f"/operations/v1/jobs/{job['job_id']}/complete", {'completion': 'guest_received'})
        human = self.h.job_for_pms('req_2003')
        self.h.post(f"/operations/v1/jobs/{human['job_id']}/complete", {'completion': 'guest_received'})
        self.h.runtime.pms_poller.cursor = None
        self.h.post('/operations/v1/time/advance', {'seconds': 1})
        snapshot = self.h.get('/operations/v1/snapshot')
        self.assertEqual(len(snapshot['jobs']), 3)
        self.assertTrue(all(j['state'] == 'done' for j in snapshot['jobs']))
        for rid in ('req_2001', 'req_2003', 'req_2006'):
            self.assertEqual(self.h.pms_service.status_updates_for(rid)[-1].status, 'completed')
        self.assertEqual(snapshot['health']['invariant_errors'], [])

    def test_overweight_unknown_and_ambiguous_text_never_assigns(self):
        for text in ('12 kg of bottled water', '100 bath towels', 'vodka', 'The usual for Mr Mor', 'towels and a revolver'):
            result = self.h.runtime.dispatch.dispatch_guest_delivery(GuestDeliveryRequest(source=JobSource.CHAT, room='304', item_text=text))
            self.assertIsNone(result.job_id, text)

    def test_two_robots_wait_for_same_lift_without_spurious_handoff(self):
        self.h.close()
        self.h = Phase9Harness(block_destination=True)
        self.h.pms_service.requests = []
        first = self.h.create_delivery()
        self.h.post('/operations/v1/time/advance', {'seconds': 1})
        self.assertTrue(self.h.lifts['1'].destination_waiting.wait(2))
        second = self.h.create_delivery(room='401')
        self.h.post('/operations/v1/time/advance', {'seconds': 1})
        time.sleep(.1)
        self.assertEqual(self.h.get(f"/operations/v1/jobs/{second['job_id']}")['job']['state'], 'assigned')
        self.h.lifts['1'].release_destination.set()
        self.await_job(first['job_id'])
        self.await_job(second['job_id'])
        self.assertFalse(self.h.get('/operations/v1/snapshot')['handoffs'])

    def test_retained_lift_reservation_waits_for_recovery_without_new_handoff(self):
        first = self.h.create_delivery()
        with self.h.runtime.state.lock:
            reservation = self.h.runtime.state.reserve_lift(
                lift_id='1', robot_id=first['robot_id'], job_id=first['job_id'],
                pickup_floor=0, destination_floor=3,
            )
            self.h.runtime.state.create_handoff(
                job_id=first['job_id'], team=Team.HOUSEKEEPING,
                reason='earlier ride requires staff recovery',
            )
        second = self.h.create_delivery(room='401')
        self.h.post('/operations/v1/time/advance', {'seconds': 1})
        waiting = self.h.wait_for(lambda s: next((j for j in s['jobs']
            if j['job_id'] == second['job_id'] and (j.get('workflow') or {}).get('phase') == 'waiting_for_lift'), None))
        self.assertEqual(waiting['state'], 'assigned')
        time.sleep(.2)
        snapshot = self.h.get('/operations/v1/snapshot')
        self.assertFalse(any(h['job_id'] == second['job_id'] for h in snapshot['handoffs']))
        self.assertTrue(snapshot['lifts'][0]['active_reservation'])
        self.h.runtime.state.release_lift_reservation(reservation.id)
        self.await_job(second['job_id'])
        self.assertFalse(any(h['job_id'] == second['job_id'] for h in self.h.get('/operations/v1/snapshot')['handoffs']))

    def test_repeated_logistics_then_downbound_collection(self):
        routes = [('STORE', 1, 'SERVICE_ROOM', 4), ('STORE', 1, 'SERVICE_ROOM', 5), ('SERVICE_ROOM', 4, 'LAUNDRY', 1)]
        for origin, level, destination, target in routes:
            result = self.h.runtime.dispatch.dispatch_logistics(LogisticsRequest(origin_point=origin, origin_level=level, destination_point=destination, target_level=target, load_description='linen'))
            job_id = result.job_id
            self.h.post('/operations/v1/time/advance', {'seconds': 1})
            self.h.wait_for(lambda s: next((j for j in s['jobs'] if j['job_id'] == job_id and (j.get('workflow') or {}).get('phase') == 'awaiting_load'), None))
            self.h.post(f'/operations/v1/jobs/{job_id}/loaded')
            self.await_job(job_id)
            self.h.post(f'/operations/v1/jobs/{job_id}/complete', {'completion': 'cart_unloaded'})
            self.assertFalse(self.h.runtime.robot_service.get('logistics_1').laden)

    def test_timeout_return_is_background_and_old_human_completion_keeps_new_assignment(self):
        result = self.h.create_delivery()
        self.h.post('/operations/v1/time/advance', {'seconds': 1})
        self.await_job(result['job_id'])
        self.h.post('/operations/v1/time/advance', {'seconds': 180})
        self.await_job(result['job_id'], 'with_human')
        # Explicit staff recovery acknowledges goods removal at the dock.
        self.h.post(f"/operations/v1/robots/{result['robot_id']}/recover", {'confirmed': True, 'note': 'goods unloaded; robot checked outside lift'})
        new = self.h.create_delivery(room='401')
        self.assertEqual(new['robot_id'], result['robot_id'])
        self.h.post(f"/operations/v1/jobs/{result['job_id']}/complete", {'completion': 'guest_received'})
        self.assertEqual(self.h.runtime.state.robots[new['robot_id']].current_job_id, new['job_id'])

    def test_cancelled_assignment_can_be_recovered_without_restart(self):
        result = self.h.create_delivery()
        self.h.runtime.agent_runner.tools.cancel_job(job_id=result['job_id'])
        recovery = self.h.runtime.operations.recovery.for_job(result['job_id'])
        self.h.post(f"/operations/v1/robots/{result['robot_id']}/recover", {
            'confirmed': True, 'note': 'cancelled load removed; robot inspected',
            'confirmed_by': 'review staff', 'recovery_id': recovery['recovery_id'],
            'expected_job_id': recovery['current_job_id'],
            'expected_generation': recovery['current_assignment_generation'],
        })
        robot = self.h.runtime.robot_service.get(result['robot_id'])
        self.assertIsNone(robot.current_job_id)
        self.assertFalse(robot.laden)
        self.assertEqual(robot.physical_level, 1)

    def test_idle_robot_fault_creates_maintenance_work(self):
        self.h.post('/operations/v1/robots/delivery_1/state', {'state': 'offline', 'reason': 'no signal at dock'})
        handoffs = self.h.get('/operations/v1/snapshot')['handoffs']
        self.assertTrue(any(h['team'] == 'maintenance' and h['related_robot_id'] == 'delivery_1' for h in handoffs))

    def test_pms_http_outages_catch_up_without_duplicate_jobs(self):
        for fault in ('server', 'timeout'):
            self.h.pms_service.fail_next(fault)
            result = self.h.post('/operations/v1/time/advance', {'seconds': 1})
            self.assertTrue(result['pms']['errors'])
        self.h.post('/operations/v1/time/advance', {'seconds': 1})
        self.assertEqual(len(self.h.get('/operations/v1/snapshot')['jobs']), 1)

    def test_logistics_edit_revalidates_manual_floor_and_updates_destination(self):
        self.h.runtime.operations.set_robot_state('logistics_1', 'busy')
        r = self.h.runtime.dispatch.dispatch_logistics(LogisticsRequest(origin_point='STORE', destination_point='SERVICE_ROOM', target_level=4, load_description='linen'))
        tools = self.h.runtime.agent_runner.tools
        with self.assertRaises(ValueError):
            tools.change_job(job_id=r.job_id, target_level=3)
        tools.change_job(job_id=r.job_id, target_level=5)
        self.assertEqual(self.h.runtime.state.jobs[r.job_id].destination_level, 5)

    def test_recovery_never_clears_an_occupied_car(self):
        self.h.close()
        self.h = Phase9Harness(block_destination=True)
        self.h.pms_service.requests = []
        r = self.h.create_delivery()
        self.h.post('/operations/v1/time/advance', {'seconds': 1})
        self.assertTrue(self.h.lifts['1'].destination_waiting.wait(2))
        self.h.post(f"/operations/v1/robots/{r['robot_id']}/fail-current-job", {'reason': 'stuck in car'})
        with self.assertRaises(AssertionError):
            self.h.post(f"/operations/v1/robots/{r['robot_id']}/recover", {'confirmed': True, 'note': 'try to clear'})
        self.assertTrue(self.h.runtime.state.active_lift_reservations())
        self.assertTrue(self.h.runtime.robot_service.get(r['robot_id']).inside_lift)
        self.h.lifts['1'].release_destination.set()
        worker = self.h.runtime.operations._workflows[r['job_id']].thread
        worker.join(timeout=2)
        self.assertFalse(worker.is_alive())
        self.assertTrue(self.h.runtime.robot_service.get(r['robot_id']).inside_lift)
        self.assertTrue(self.h.runtime.state.active_lift_reservations())
