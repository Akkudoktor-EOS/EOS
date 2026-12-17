"""Transient EOS outages must not interrupt an already authorized charge immediately."""
from copy import deepcopy
from datetime import timedelta
import unittest
from unittest.mock import Mock
from custom_components.eos_energiezentrale.energy.control.controller import Controller
from custom_components.eos_energiezentrale.const import DEFAULTS
from custom_components.eos_energiezentrale.energy.control.settings import Configuration
from helpers.common import NOW, instruction, temporary_project_directory


class EOSGraceRequirements(unittest.TestCase):
    def controller(self):
        directory=self.enterContext(temporary_project_directory())
        config=Configuration(dict(DEFAULTS),Mock(),directory)
        config.eos=Mock()
        config.eos.solution.return_value={}
        app=Controller(Mock(),config)
        return app,config.eos

    def plan(self,when=NOW,mode="GRID_SUPPORT_IMPORT"):
        return {"generated_at":when.isoformat(),"instructions":[instruction(when,"NON_EXPORT"),
                {**instruction(when,mode),"resource_id":"ev1"}]}

    def test_forecast_warning_waits_five_minutes_including_initial_startup(self):
        app,_=self.controller()
        app.apply_eos_forecast(None,NOW,TimeoutError())
        for elapsed in (0,60,299):
            self.assertNotIn('forecast',app.snapshot(NOW+timedelta(seconds=elapsed))['errors'])
        # The threshold is evaluated even while a background retry is pending.
        self.assertEqual(app.snapshot(NOW+timedelta(seconds=300))['errors']['forecast'],'TimeoutError')

    def test_repeated_forecast_failures_do_not_extend_the_warning_deadline(self):
        app,_=self.controller()
        for elapsed in (0,60,120,180,240):
            app.apply_eos_forecast(None,NOW+timedelta(seconds=elapsed),OSError())
        self.assertEqual(app.snapshot(NOW+timedelta(seconds=300))['errors']['forecast'],'OSError')

    def test_forecast_recovery_clears_warning_and_a_new_outage_gets_a_full_grace_period(self):
        app,_=self.controller()
        app.apply_eos_forecast(None,NOW,TimeoutError())
        self.assertIn('forecast',app.snapshot(NOW+timedelta(seconds=300))['errors'])
        app.apply_eos_forecast({},NOW+timedelta(seconds=301))
        self.assertNotIn('forecast',app.snapshot(NOW+timedelta(seconds=301))['errors'])
        app.apply_eos_forecast(None,NOW+timedelta(seconds=310),TimeoutError())
        self.assertNotIn('forecast',app.snapshot(NOW+timedelta(seconds=609))['errors'])
        self.assertIn('forecast',app.snapshot(NOW+timedelta(seconds=610))['errors'])

    def test_brief_forecast_failure_is_forgotten_after_a_successful_response(self):
        app,_=self.controller()
        app.apply_eos_forecast(None,NOW,TimeoutError())
        app.apply_eos_forecast({},NOW+timedelta(seconds=60))
        self.assertNotIn('forecast',app.snapshot(NOW+timedelta(hours=1))['errors'])

    def test_forecast_failure_keeps_its_own_deadline_when_plans_still_arrive(self):
        app,_=self.controller()
        app.apply_eos_forecast(None,NOW,TimeoutError())
        app.apply_eos_plan(self.plan(NOW+timedelta(seconds=240)),NOW+timedelta(seconds=240))
        result=app.snapshot(NOW+timedelta(seconds=300))
        self.assertNotIn('eos',result['errors'])
        self.assertIn('forecast',result['errors'])

    def test_bad_forecast_is_removed_during_warning_grace_period(self):
        app,_=self.controller()
        solution={'start_solution_datetime':NOW.isoformat(),'interval_seconds':900,
                  'parameters':{'ems':{'pv_forecast_wh':[1000]}},'result':{}}
        app.apply_eos_forecast(solution,NOW)
        self.assertTrue(app.forecast)
        app.apply_eos_forecast(None,NOW+timedelta(seconds=60),TimeoutError())
        self.assertEqual(app.forecast,[])
        self.assertNotIn('forecast',app.snapshot(NOW+timedelta(seconds=60))['errors'])

    def test_timeout_keeps_last_plan_for_five_minutes_without_sliding_deadline(self):
        app,eos=self.controller()
        eos.plan.return_value=self.plan()
        app.update_eos(NOW,0)
        eos.plan.side_effect=TimeoutError("offline")
        app.update_eos(NOW+timedelta(seconds=15),15)
        for elapsed in (30,150,314):
            app.update_eos(NOW+timedelta(seconds=elapsed),elapsed)
            self.assertEqual(app.order_for("ev1",NOW+timedelta(seconds=elapsed)).mode,"GRID_SUPPORT_IMPORT")
        self.assertIsNone(app.order_for("ev1",NOW+timedelta(seconds=315)))

    def test_incomplete_or_empty_responses_do_not_replace_the_valid_vehicle_instruction(self):
        app,eos=self.controller()
        original=self.plan()
        eos.plan.return_value=original
        app.update_eos(NOW,0)
        # Even a subsequently mutated response cannot modify the cached plan.
        original["instructions"].clear()
        for elapsed,reply in ((15,None),(30,{"generated_at":NOW.isoformat(),"instructions":[]}),
                              (45,{"generated_at":NOW.isoformat(),"instructions":[instruction(NOW,"IDLE")]})):
            eos.plan.return_value=reply
            app.update_eos(NOW+timedelta(seconds=elapsed),elapsed)
            self.assertEqual(app.order_for("ev1",NOW+timedelta(seconds=elapsed)).mode,"GRID_SUPPORT_IMPORT")
        self.assertIsNone(app.order_for("ev1",NOW+timedelta(seconds=315)))

    def test_new_stop_instruction_is_effective_without_waiting_for_grace(self):
        app,eos=self.controller()
        eos.plan.return_value=self.plan()
        app.update_eos(NOW,0)
        eos.plan.side_effect=TimeoutError()
        app.update_eos(NOW+timedelta(seconds=15),15)
        eos.plan.side_effect=None
        eos.plan.return_value=self.plan(NOW+timedelta(seconds=30),"IDLE")
        app.update_eos(NOW+timedelta(seconds=30),30)
        self.assertEqual(app.order_for("ev1",NOW+timedelta(seconds=30)).mode,"IDLE")
        self.assertNotIn("ev1",app.snapshot(NOW+timedelta(seconds=30))["eos_cache"])

    def test_scheduled_stop_in_cached_plan_and_explicit_expiry_are_still_honored(self):
        app,eos=self.controller()
        plan=self.plan()
        plan["instructions"].append({**instruction(NOW+timedelta(seconds=45),"IDLE"),"resource_id":"ev1"})
        plan["valid_until"]=(NOW+timedelta(seconds=60)).isoformat()
        eos.plan.return_value=plan
        app.update_eos(NOW,0)
        eos.plan.side_effect=TimeoutError()
        app.update_eos(NOW+timedelta(seconds=15),15)
        self.assertEqual(app.order_for("ev1",NOW+timedelta(seconds=45)).mode,"IDLE")
        self.assertIsNone(app.order_for("ev1",NOW+timedelta(seconds=60)))

    def test_initial_start_without_a_previous_plan_does_not_invent_charging(self):
        app,eos=self.controller()
        eos.plan.side_effect=TimeoutError()
        app.update_eos(NOW,0)
        self.assertIsNone(app.order_for("ev1",NOW))
        self.assertEqual(app.snapshot(NOW)["eos_cache"],{})

    def test_old_response_cannot_undo_a_newer_stop_plan(self):
        app,eos=self.controller()
        eos.plan.return_value=self.plan(NOW,"IDLE")
        app.update_eos(NOW,0)
        eos.plan.return_value=self.plan(NOW-timedelta(seconds=30),"GRID_SUPPORT_IMPORT")
        app.update_eos(NOW+timedelta(seconds=15),15)
        self.assertEqual(app.order_for("ev1",NOW+timedelta(seconds=15)).mode,"IDLE")


class EOSRunForecastRequirements(unittest.TestCase):
    controller=EOSGraceRequirements.controller

    @staticmethod
    def health(stage):
        return {'status':'alive','energy-management':{'stage':stage}}

    def test_last_forecast_stays_while_eos_computes_and_the_new_one_follows_at_once(self):
        app,eos=self.controller()
        solution={'start_solution_datetime':NOW.isoformat(),'interval_seconds':900,
                  'parameters':{'ems':{'pv_forecast_wh':[1000]}},'result':{}}
        eos.health.return_value=self.health('IDLE')
        eos.solution.return_value=solution
        app.update_eos(NOW,0)
        shown=deepcopy(app.forecast)
        self.assertTrue(shown)
        # During the computation the solution is not read, so its intermediate state never shows.
        eos.health.return_value=self.health('OPTIMIZATION')
        eos.solution.side_effect=TimeoutError('busy')
        for elapsed in (60,120,180):
            app.update_eos(NOW+timedelta(seconds=elapsed),elapsed)
        self.assertEqual(eos.solution.call_count,1)
        self.assertEqual(app.forecast,shown)
        self.assertEqual(app.snapshot(NOW+timedelta(seconds=180))['eos_run']['state'],'calculating')
        # The finished run is read at once, not only after the next minute.
        eos.health.return_value=self.health('IDLE')
        eos.solution.side_effect=None
        app.update_eos(NOW+timedelta(seconds=195),195)
        self.assertEqual(eos.solution.call_count,2)

    def test_a_stuck_computation_no_longer_holds_the_forecast(self):
        app,eos=self.controller()
        eos.health.return_value=self.health('OPTIMIZATION')
        app.update_eos(NOW,0)
        self.assertEqual(eos.solution.call_count,0)
        app.update_eos(NOW+timedelta(seconds=900),900)
        self.assertEqual(eos.solution.call_count,1)


class ForecastFailureReasons(unittest.TestCase):
    """The cause of a failed forecast read reaches the notice text (#146)."""

    def controller(self):
        directory=self.enterContext(temporary_project_directory())
        config=Configuration(dict(DEFAULTS),Mock(),directory)
        config.eos=Mock()
        return Controller(Mock(),config)

    def notice(self,app,when):
        from custom_components.eos_energiezentrale.energy.views.status import view_state
        return next(item for item in view_state(app.snapshot(when),when)['notices'] if item['code']=='forecast')

    def test_each_cause_selects_its_own_text_and_a_new_cause_replaces_the_old_one(self):
        from urllib.error import HTTPError, URLError
        from custom_components.eos_energiezentrale.energy.sdk.failures import SolutionStartUnknown
        app=self.controller()
        later=NOW+timedelta(seconds=300)
        for error,reason in ((SolutionStartUnknown('EOS solution start is unknown'),'start_unknown'),
                             (TimeoutError('busy'),'timeout'),
                             (URLError(TimeoutError('busy')),'timeout'),
                             (URLError(ConnectionRefusedError()),'unreachable'),
                             (HTTPError('http://eos/private',500,'Internal',{},None),'http_error'),
                             (ValueError('broken'),'invalid_solution'),
                             (RuntimeError('odd'),'unknown')):
            with self.subTest(reason=reason):
                app.apply_eos_forecast(None,NOW,error)
                notice=self.notice(app,later)
                self.assertEqual(notice['message'],'notice.forecast_'+reason)
                self.assertEqual(notice['details']['reason'],reason)
                self.assertNotIn('private',str(notice))

    def test_an_unknown_reason_keeps_the_generic_text(self):
        from custom_components.eos_energiezentrale.energy.views.status import view_state
        data={'errors':{'forecast':'ValueError'},'error_details':{'forecast':{'reason':'something_new'}}}
        notice=next(item for item in view_state(data,NOW)['notices'] if item['code']=='forecast')
        self.assertEqual(notice['message'],'notice.forecast')
