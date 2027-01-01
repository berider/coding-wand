import contextlib
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import panel
import panel_runtime as runtime

BASE = json.loads(Path(__file__).resolve().parent.parent.joinpath('members.json').read_text())


class DiscussionCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='brothers-state-'); self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name); self.d = self.root/'discussion'
        panel.save(self.root/'members.json',BASE); panel.write(self.root/'question.md','Synthetic question')
        with contextlib.redirect_stdout(io.StringIO()):
            panel.cmd_init(SimpleNamespace(dir=str(self.d),question=str(self.root/'question.md'),members=str(self.root/'members.json')))

    def complete(self,rnd,only=None,fail=None,reports=None):
        with panel.lock(self.d):
            state,meta,qs=panel.begin_round(self.d,rnd,only)
            def fake(key,*_):
                if key==fail: raise RuntimeError('partial and failed')
                return 'FINAL_'+rnd+'_'+key, (reports or {}).get(key), []
            with patch.object(panel,'run_cli',side_effect=fake):
                for key in state['targets']:
                    panel.run_member(self.d,state,meta,key,BASE[key],qs[key],lambda:False,1)
            state['status']='failed' if fail else 'succeeded'
            panel.save(self.d/'attempts'/state['attempt']/'runner.json',state)
        return state

    def supervise(self,max_parallel,fake):
        for sig in (signal.SIGTERM,signal.SIGINT,signal.SIGHUP): self.addCleanup(signal.signal,sig,signal.getsignal(sig))
        with panel.lock(self.d):
            state,meta,qs=panel.begin_round(self.d,'r1')
            with patch.object(panel,'run_cli',side_effect=fake) as run:
                panel.supervise(self.d,state,meta,qs,5,max_parallel)
        return run,{k:panel.load(self.d/'r1'/f'{k}.rc.json')['status'] for k in panel.KEYS}


class StateTests(DiscussionCase):
    def test_complete_round_enters_next(self):
        self.complete('r1'); self.complete('r2'); self.complete('r3')
        self.assertIn('FINAL_r3',panel.answer(self.d,'r3','agy'))

    def test_failed_partial_cannot_enter_next_round(self):
        self.complete('r1',fail='agy')
        panel.write(self.d/'r1/agy.md','PARTIAL')
        with self.assertRaises(ValueError): panel.dependencies(self.d,'r2')

    def test_missing_receipt_cannot_enter_next(self):
        self.complete('r1'); (self.d/'r1/codex.rc.json').unlink()
        with self.assertRaises(ValueError): panel.dependencies(self.d,'r2')

    def test_tampered_answer_rejected(self):
        self.complete('r1'); panel.write(self.d/'r1/claude.md','tampered')
        with self.assertRaises(ValueError): panel.dependencies(self.d,'r2')

    def test_tampered_question_rejected(self):
        self.complete('r1'); panel.write(self.d/'question.md','different')
        with self.assertRaises(ValueError): panel.answer(self.d,'r1','agy')

    def test_rerun_archives_dependent_rounds_and_keeps_others(self):
        self.complete('r1'); self.complete('r2'); self.complete('r3')
        old=panel.load(self.d/'r1/claude.rc.json')
        self.complete('r1',only='agy')
        self.assertFalse((self.d/'r2').exists()); self.assertFalse((self.d/'r3').exists())
        self.assertEqual(old,panel.load(self.d/'r1/claude.rc.json'))
        self.assertTrue(any((self.d/'history').glob('r2-*')))

    def test_bundle_refuses_failed_round_and_does_not_overwrite(self):
        self.complete('r1',fail='agy'); out=self.root/'bundle.md'; out.write_text('KEEP')
        with self.assertRaises(ValueError): panel.cmd_bundle(SimpleNamespace(dir=str(self.d),out=str(out),synthesis=None))
        self.assertEqual(out.read_text(),'KEEP')

    def test_bundle_uses_only_valid_current_answers(self):
        self.complete('r1'); self.complete('r2'); self.complete('r1',only='agy')
        out=self.root/'bundle.md'
        with contextlib.redirect_stdout(io.StringIO()): panel.cmd_bundle(SimpleNamespace(dir=str(self.d),out=str(out),synthesis=None))
        self.assertNotIn('FINAL_r2',out.read_text())

    def test_concurrent_lock_blocks_start_and_bundle(self):
        with panel.lock(self.d):
            self.assertTrue(panel.is_running(self.d))
            with self.assertRaises(ValueError):
                with panel.lock(self.d): pass
            with self.assertRaises(ValueError): panel.cmd_bundle(SimpleNamespace(dir=str(self.d),out=str(self.root/'x'),synthesis=None))
        self.assertFalse(panel.is_running(self.d))

    def test_parent_close_does_not_release_inherited_lock(self):
        readfd,writefd=os.pipe()
        with panel.lock(self.d):
            pid=os.fork()
            if pid==0:
                os.close(writefd); os.read(readfd,1); os._exit(0)
        os.close(readfd)
        try: self.assertTrue(panel.is_running(self.d))
        finally: os.write(writefd,b'x'); os.close(writefd); os.waitpid(pid,0)
        self.assertFalse(panel.is_running(self.d))

    def test_old_cancel_token_does_not_cancel_new_attempt(self):
        old=self.complete('r1'); panel.write(self.d/f'stop-{old["attempt"]}','cancel')
        new=self.complete('r1'); self.assertNotEqual(old['attempt'],new['attempt'])
        self.assertFalse((self.d/f'stop-{new["attempt"]}').exists())

    def test_dead_runner_does_not_wait_forever(self):
        with panel.lock(self.d): panel.begin_round(self.d,'r1')
        rows,done=panel.round_state(self.d,'r1',BASE)
        self.assertTrue(done); self.assertTrue(all(s['status']=='unconfirmed' for _,_,s in rows))

    def test_lock_does_not_imply_member_is_running(self):
        with panel.lock(self.d):
            state,meta,qs=panel.begin_round(self.d,'r1')
            with patch.object(panel,'run_cli',return_value=('answer',None,[])):
                panel.run_member(self.d,state,meta,'claude',BASE['claude'],qs['claude'],lambda:False,1)
            with patch.object(panel,'run_cli',side_effect=ValueError('fixture failure')):
                panel.run_member(self.d,state,meta,'agy',BASE['agy'],qs['agy'],lambda:False,1)
            rows,done=panel.round_state(self.d,'r1',BASE)
            self.assertFalse(done)
            self.assertEqual([r['status'] for _,_,r in rows],['unconfirmed','unconfirmed','failed'])
            self.assertIn('not checked yet',rows[0][2]['error'])
            self.assertIn('no receipt yet',rows[1][2]['error'])
            stale=panel.load(self.d/'r1/agy.rc.json'); stale['context']='stale'
            panel.save(self.d/'r1/agy.rc.json',stale)
            self.assertEqual(panel.round_state(self.d,'r1',BASE)[0][2][2]['status'],'unconfirmed')

    def test_mixed_and_unreported_models_reach_status_and_bundle(self):
        reports={'claude':('claude-one','claude-two'),'agy':'gemini-test'}
        self.complete('r1',reports=reports)
        rows,done=panel.round_state(self.d,'r1',BASE); self.assertTrue(done)
        self.assertIsNone(rows[0][2]['reported_model'])
        self.assertEqual(rows[0][2]['reported_models'],list(reports['claude']))
        buf=io.StringIO(); out=self.root/'bundle.md'
        with contextlib.redirect_stdout(buf):
            panel.print_state(rows)
            panel.cmd_bundle(SimpleNamespace(dir=str(self.d),out=str(out),synthesis=None))
        for output in (buf.getvalue(),out.read_text()):
            self.assertIn('which one wrote the answer is not known',output)
            self.assertIn('claude-one, claude-two',output)
            self.assertIn('not reported by the CLI',output)
            self.assertIn('gemini-test',output)

    def test_init_does_not_say_that_all_three_take_part(self):
        out=io.StringIO(); again=SimpleNamespace(dir=str(self.root/'another'),question=str(self.root/'question.md'),members=str(self.root/'members.json'))
        with contextlib.redirect_stdout(out): panel.cmd_init(again)
        for key in panel.KEYS: self.assertIn(f'{BASE[key]["model"]} if {runtime.NAMES[key]} takes part',out.getvalue())

    def test_a_round_in_which_nobody_looked_anything_up_says_so(self):
        silent={'claude':{'type':'result','num_turns':1},'codex':{'type':'item.completed','item':{'type':'agent_message','text':'x'}},
                'agy':{'event':'result','result':{}}}
        searched={**silent,'agy':{'event':'step_update','step_update':{'step_type':'tool','tool_name':'search_web'}}}
        for said,line in ((silent,True),(searched,False)):
            def fake(key,member,prompt,work,*_): panel.write(Path(work)/'stdout.log',json.dumps(said[key])); return 'answer',None,[]
            self.supervise(3,fake); out=io.StringIO()
            with contextlib.redirect_stdout(out): panel.cmd_wait(SimpleNamespace(dir=str(self.d),round='r1',timeout=0))
            self.assertEqual('No member looked anything up on the web in this round' in out.getvalue(),line,out.getvalue())

    def test_stale_failures_do_not_survive_question_or_dependency_change(self):
        self.complete('r1')
        self.complete('r2',fail='agy')
        def status():
            return [r['status'] for _,_,r in panel.round_state(self.d,'r2',BASE)[0]]
        self.assertEqual(status(),['succeeded','succeeded','failed'])
        earlier=self.d/'r1/codex.md'; original=earlier.read_bytes()
        earlier.write_text('changed upstream')
        self.assertEqual(status(),['unconfirmed']*3)
        earlier.write_bytes(original)
        (self.d/'question.md').write_text('changed question')
        self.assertEqual(status(),['unconfirmed']*3)

    def test_bad_receipt_is_local_and_cannot_publish_a_report(self):
        state=self.complete('r1',reports={'claude':('claude-a','claude-b')})
        slot=self.d/'r1/claude.rc.json'
        source=self.d/'attempts'/state['attempt']/'claude/receipt.json'
        good=panel.load(source)
        out=self.root/'bundle.md'; out.write_text('KEEP')
        for slot_record,attempt_record in [
                (dict(good,reported_models=['made-up','other']),good),
                ([],good),(good,[]),
                (dict(good,reported_models=[1,2]),dict(good,reported_models=[1,2]))]:
            with self.subTest(slot=type(slot_record).__name__,attempt=type(attempt_record).__name__):
                panel.save(slot,slot_record);panel.save(source,attempt_record)
                rows,_=panel.round_state(self.d,'r1',BASE)
                self.assertEqual([r['status'] for _,_,r in rows],['unconfirmed','succeeded','succeeded'])
                with contextlib.redirect_stdout(io.StringIO()): panel.print_state(rows)
                with self.assertRaises(ValueError):
                    panel.cmd_bundle(SimpleNamespace(dir=str(self.d),out=str(out),synthesis=None))
                self.assertEqual(out.read_text(),'KEEP')

    def test_cancelled_receipt_needs_matching_original(self):
        state=self.complete('r1',fail='agy')
        slot=self.d/'r1/agy.rc.json'
        original=self.d/'attempts'/state['attempt']/'agy/receipt.json'
        changed=dict(panel.load(slot),status='cancelled')
        panel.save(slot,changed)
        self.assertEqual(panel.round_state(self.d,'r1',BASE)[0][2][2]['status'],'unconfirmed')
        panel.save(original,changed)
        self.assertEqual(panel.round_state(self.d,'r1',BASE)[0][2][2]['status'],'cancelled')

    def test_cli_warnings_recorded_in_receipt(self):
        with panel.lock(self.d):
            state,meta,qs=panel.begin_round(self.d,'r1')
            with patch.object(panel,'run_cli',return_value=('FINAL',None,['codex before turn: notice'])):
                panel.run_member(self.d,state,meta,'codex',BASE['codex'],qs['codex'],lambda:False,1)
        receipt=panel.load(self.d/'r1/codex.rc.json')
        self.assertEqual((receipt['status'],receipt['warnings']),('succeeded',['codex before turn: notice']))

    def test_cancel_after_member_completion_still_invalidates_round(self):
        state=self.complete('r1'); state['status']='cancelled'
        panel.save(self.d/'attempts'/state['attempt']/'runner.json',state)
        with self.assertRaises(ValueError): panel.dependencies(self.d,'r2')

    def test_real_background_stop_keeps_other_process_alive(self):
        unrelated=subprocess.Popen([sys.executable,'-c','import time;time.sleep(20)'])
        args=SimpleNamespace(dir=str(self.d),round='r1',only=None,words=None,member_timeout=10)
        def fake(key,member,prompt,work,timeout,cancel):
            while not cancel(): time.sleep(.02)
            raise RuntimeError('cancelled')
        try:
            with patch.object(panel,'preflight',return_value=(list(panel.KEYS),{},[])), patch.object(panel,'run_cli',side_effect=fake), contextlib.redirect_stdout(io.StringIO()): panel.cmd_start(args)
            self.assertTrue(panel.is_running(self.d))
            with self.assertRaises(ValueError): panel.cmd_start(args)
            with contextlib.redirect_stdout(io.StringIO()): panel.cmd_stop(SimpleNamespace(dir=str(self.d),timeout=3))
            state=panel.load(self.d/'active.json')
            os.waitpid(state['pid'],0)
            self.assertEqual(state['status'],'cancelled')
            self.assertIsNone(unrelated.poll())
            self.assertFalse(panel.is_running(self.d))
        finally:
            unrelated.terminate(); unrelated.wait(timeout=3)

    def stop_round(self,rnd,how,answered=('claude','codex')):
        state=self.complete(rnd,fail=next(k for k in panel.KEYS if k not in answered))
        state['status']=how; panel.save(self.d/'attempts'/state['attempt']/'runner.json',state)

    def test_one_member_is_not_paid_again_in_a_round_that_was_stopped(self):
        for how in ('abandoned','cancelled','running'):
            with self.subTest(how=how):
                self.stop_round('r1',how); before=panel.load(self.d/'r1/round.json')
                with panel.lock(self.d), self.assertRaisesRegex(ValueError,'whole round again'): panel.begin_round(self.d,'r1','agy')
                self.assertEqual(panel.load(self.d/'r1/round.json'),before); self.assertTrue((self.d/'r1/agy.rc.json').exists())
        self.complete('r1'); self.assertTrue(panel.dependencies(self.d,'r2'))

    def test_one_member_can_run_again_after_a_failure_even_if_that_run_was_stopped(self):
        self.complete('r1',fail='agy')
        state=self.complete('r1',only='agy',fail='agy'); state['status']='abandoned'
        panel.save(self.d/'attempts'/state['attempt']/'runner.json',state)
        self.complete('r1',only='agy'); self.assertTrue(panel.dependencies(self.d,'r2'))

    def bundle(self):
        out=self.root/'bundle.md'; out.unlink(missing_ok=True); said=io.StringIO()
        with contextlib.redirect_stdout(said): panel.cmd_bundle(SimpleNamespace(dir=str(self.d),out=str(out),synthesis=None))
        return out.read_text(),said.getvalue()

    def test_a_stopped_last_round_is_left_out_of_the_record_and_named(self):
        self.complete('r1')
        for how in ('abandoned','cancelled'):
            with self.subTest(how=how):
                self.stop_round('r2',how); text,said=self.bundle()
                self.assertIn('FINAL_r1_agy',text); self.assertNotIn('FINAL_r2',text)
                self.assertIn(f'# r2\nThis round was stopped before it was complete ({how})',text); self.assertIn('r2 was stopped',said)
        self.complete('r2'); self.assertIn('FINAL_r2_agy',self.bundle()[0])

    def test_no_record_from_a_stopped_first_round_or_a_failed_or_damaged_last_one(self):
        self.stop_round('r1','abandoned')
        with self.assertRaises(ValueError): self.bundle()
        self.complete('r1'); self.complete('r2',fail='agy')
        with self.assertRaises(ValueError): self.bundle()
        self.complete('r2'); panel.write(self.d/'r2/codex.md','tampered')
        with self.assertRaises(ValueError): self.bundle()

    def test_max_parallel_bounds_running_clis(self):
        import threading
        for limit in (1,2,3):
            guard,live,peak=threading.Lock(),[0],[0]
            def fake(key,*_):
                with guard: live[0]+=1; peak[0]=max(peak[0],live[0])
                time.sleep(.3)
                with guard: live[0]-=1
                return 'FINAL_'+key,None,[]
            with self.subTest(limit=limit):
                _,statuses=self.supervise(limit,fake)
                self.assertEqual(peak[0],limit); self.assertEqual(set(statuses.values()),{'succeeded'})

    def test_cancel_while_waiting_for_a_slot_never_starts_member(self):
        started=[]
        def fake(key,member,prompt,work,timeout,cancel):
            started.append(key)
            panel.write(self.d/f'stop-{panel.load(self.d/"active.json")["attempt"]}','cancel')
            while not cancel(): time.sleep(.02)
            raise RuntimeError('cancelled')
        run,statuses=self.supervise(1,fake)
        self.assertEqual(len(started),1); self.assertEqual(set(statuses.values()),{'cancelled'})

    def test_max_parallel_flag_default_and_bounds(self):
        with patch('sys.argv',['panel.py','start','--dir',str(self.d),'--round','r1']), patch.object(panel,'cmd_start') as start:
            panel.main()
        self.assertEqual(start.call_args[0][0].max_parallel,2)
        for bad in ('0','4'):
            with self.subTest(bad=bad), patch('sys.argv',['panel.py','start','--dir',str(self.d),'--round','r1','--max-parallel',bad]):
                with patch.object(panel,'cmd_start'), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit): panel.main()

    def test_wait_slice_default_and_limits(self):
        def parsed(*extra):
            with patch('sys.argv',['panel.py',*extra]), patch.object(panel,'cmd_wait') as wait, patch.object(panel,'cmd_stop') as stop:
                panel.main()
            return (wait.call_args or stop.call_args)[0][0].timeout
        self.assertEqual(parsed('wait','--dir','x','--round','r1'),100)
        self.assertEqual(parsed('wait','--dir','x','--round','r1','--timeout','120'),120)
        self.assertEqual(parsed('stop','--dir','x'),15)
        for extra in (('wait','--dir','x','--round','r1','--timeout','121'),('stop','--dir','x','--timeout','61')):
            with self.subTest(extra=extra), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit): parsed(*extra)

    def test_cancel_during_preflight_never_starts_members(self):
        args=SimpleNamespace(dir=str(self.d),round='r1',only=None,words=None,member_timeout=10)
        def preflight(mem,cancelled,fixed):
            state=panel.load(self.d/'active.json')
            self.assertEqual(state['status'],'preflight')
            panel.write(self.d/f'stop-{state["attempt"]}','cancel')
            self.assertTrue(cancelled()); return (list(panel.KEYS),{},[])
        with patch.object(panel,'preflight',side_effect=preflight), patch.object(panel,'run_cli') as run:
            with self.assertRaises(RuntimeError): panel.cmd_start(args)
            run.assert_not_called()
        self.assertEqual(panel.load(self.d/'active.json')['status'],'cancelled')
        self.assertFalse((self.d/'r1').exists())
        self.assertFalse(panel.is_running(self.d))


HOST = """
import sys
sys.dont_write_bytecode = True
sys.path.insert(0, {scripts!r})
import panel, panel_runtime
panel.preflight = lambda *a: (list(panel.KEYS), {{}}, [])
panel.ABANDONED_AFTER = 1.5
def member(key, member, prompt, work, timeout, cancel):
    code = 'import os,sys,time;open(sys.argv[1],"w").write(str(os.getpid()));time.sleep(60)'
    rc, out, reason = panel_runtime.execute([sys.executable, '-c', code, {root!r} + '/member-' + key], '', '/', {{}}, timeout, cancel)
    raise RuntimeError(reason)
panel.run_cli = member
sys.argv = ['panel.py'] + sys.argv[1:]
panel.main()
"""


def alive(pid):
    try: return Path(f'/proc/{pid}/stat').read_text().rpartition(')')[2].split()[0]!='Z'
    except OSError: return False


def until(what,seconds=30):
    deadline=time.monotonic()+seconds
    while not what() and time.monotonic()<deadline: time.sleep(.05)
    return what()


class AbandonedTests(DiscussionCase):
    @unittest.skipUnless(sys.platform.startswith('linux'),'looks at /proc')
    def test_a_round_nobody_waits_for_ends_itself_and_its_members(self):
        host=self.root/'host.py'; host.write_text(HOST.format(scripts=str(Path(panel.__file__).resolve().parent),root=str(self.root)))
        run=f'"{sys.executable}" "{host}"'
        turn=subprocess.Popen(['/bin/sh','-c',f'{run} start --dir "{self.d}" --round r1 && {run} wait --dir "{self.d}" --round r1 --timeout 60'],
                              start_new_session=True,stdout=subprocess.DEVNULL)
        def state(): return panel.load(self.d/'active.json') if (self.d/'active.json').exists() else {}
        def members(): return [int(p.read_text() or 0) for p in self.root.glob('member-*')]
        try:
            self.assertTrue(until(lambda: len(members())==2 and all(members())),state())
            time.sleep(3)
            self.assertEqual(state()['status'],'running'); self.assertTrue(all(map(alive,members())))
        finally:
            os.killpg(turn.pid,signal.SIGKILL); turn.wait(timeout=10)
            runner=state().get('pid')
            if runner: self.addCleanup(lambda: alive(runner) and os.kill(runner,signal.SIGTERM))
        self.assertTrue(alive(runner))
        self.assertTrue(until(lambda: not alive(runner)),state())
        self.assertEqual(state()['status'],'abandoned'); self.assertFalse(any(map(alive,members())))
        self.assertEqual(len(members()),2,'the third member was never started'); self.assertFalse(panel.is_running(self.d))
        rows,_=panel.round_state(self.d,'r1',BASE)
        self.assertEqual([st['status'] for _,_,st in rows],['abandoned']*3); self.assertIn('nobody asked',rows[0][2]['error'])
        with self.assertRaises(ValueError): panel.dependencies(self.d,'r2')

    def test_wait_and_status_both_count_and_a_changed_clock_does_not(self):
        clock=[0.0]
        with patch.object(panel.time,'monotonic',side_effect=lambda: clock[0]):
            stop=panel.Stop(self.d,'0'*32); self.assertEqual(stop(),'')
            for command,args in ((panel.cmd_status,{}),(panel.cmd_wait,{'round':'r1','timeout':0})):
                clock[0]+=panel.ABANDONED_AFTER-1; self.assertEqual(stop(),'')
                time.sleep(.05)
                with contextlib.redirect_stdout(io.StringIO()), contextlib.suppress(SystemExit): command(SimpleNamespace(dir=str(self.d),**args))
                clock[0]+=panel.ABANDONED_AFTER-1; self.assertEqual(stop(),'',command.__name__)
            os.utime(self.d/panel.WATCHED,(1,1)); clock[0]+=panel.ABANDONED_AFTER-1; self.assertEqual(stop(),'')
            clock[0]+=panel.ABANDONED_AFTER; self.assertEqual(stop(),'abandoned')
            with contextlib.redirect_stdout(io.StringIO()): panel.cmd_status(SimpleNamespace(dir=str(self.d)))
            self.assertEqual(stop(),'abandoned')

    def test_a_round_that_was_complete_is_not_called_abandoned(self):
        with patch.object(panel,'ABANDONED_AFTER',.5):
            def late(key,*_): return 'FINAL_'+key,None,[]
            real=panel.load
            def slow(path):
                if str(path).endswith('claude.rc.json'): time.sleep(.6)
                return real(path)
            with patch.object(panel,'load',side_effect=slow): _,statuses=self.supervise(3,late)
        self.assertEqual(set(statuses.values()),{'succeeded'}); self.assertEqual(panel.load(self.d/'active.json')['status'],'succeeded')


class NativeResults(unittest.TestCase):
    def test_model_usage_without_single_attribution(self):
        base=dict(type='result',subtype='success',is_error=False,result='answer')
        for models,expected in [({},None),({'claude-b':{},'claude-a':{}},('claude-a','claude-b'))]:
            self.assertEqual(runtime.parse_result('claude',json.dumps(dict(base,modelUsage=models))),('answer',expected,[]))

    def test_runtime_does_not_validate_a_mixed_report_as_a_single_model(self):
        base=dict(type='result',subtype='success',is_error=False,result='answer')
        for usage in ({'claude-other':{}},{'claude-b':{},'claude-a':{}}):
            out=dict(out=json.dumps(dict(base,modelUsage=usage)),err='')
            with (tempfile.TemporaryDirectory() as work, patch.object(runtime,'prepare',return_value=[]),
                  patch.object(runtime,'execute',return_value=(0,out,None))):
                if len(usage)==1:
                    with self.assertRaisesRegex(RuntimeError,'different model'):
                        runtime.run('claude',BASE['claude'],'test',work,1,lambda:False)
                else:
                    self.assertEqual(runtime.run('claude',BASE['claude'],'test',work,1,lambda:False),
                                     ('answer',('claude-a','claude-b'),[]))

    def test_claude_final(self):
        raw=json.dumps({'type':'result','subtype':'success','is_error':False,'result':'yes','modelUsage':{'claude-fable-5-2':{}}})
        self.assertEqual(runtime.parse_result('claude',raw),('yes','claude-fable-5-2',[]))

    def test_claude_answer_that_is_not_whole_rejected(self):
        for reason in ('max_tokens','model_context_window_exceeded','refusal','tool_use','pause_turn'):
            raw=json.dumps({'type':'result','subtype':'success','is_error':False,'result':'half an ans','stop_reason':reason})
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError,'no whole answer'): runtime.parse_result('claude',raw)
        raw=json.dumps({'type':'result','subtype':'success','is_error':False,'result':'whole','stop_reason':'end_turn'})
        self.assertEqual(runtime.parse_result('claude',raw)[0],'whole')

    CLAUDE={'type':'result','subtype':'success','is_error':False,'result':'whole','stop_reason':'end_turn','permission_denials':[],
            'usage':{'server_tool_use':{'web_search_requests':0,'web_fetch_requests':0}},'modelUsage':{'claude-fable-5-2':{}}}

    def test_claude_used_the_web(self):
        used={**self.CLAUDE,'usage':{'server_tool_use':{'web_search_requests':2}},'modelUsage':{'claude-fable-5-2':{},'claude-haiku-5-5':{}}}
        self.assertEqual(runtime.parse_result('claude',json.dumps(used)),('whole',('claude-fable-5-2','claude-haiku-5-5'),[]))
        denied={**self.CLAUDE,'permission_denials':[{'tool_name':'WebFetch'}]}
        self.assertEqual(runtime.parse_result('claude',json.dumps(denied)),('whole','claude-fable-5-2',['claude: denied WebFetch']))

    def test_whether_a_member_looked_nothing_up(self):
        claude=lambda **more: json.dumps({**self.CLAUDE,**more})
        search=self.step('tool',tool_name='search_web')
        found={'type':'item.completed','item':{'type':'web_search','query':'synthetic'}}
        script={'type':'item.started','item':{'type':'tool_call','tool':'exec'}}
        for key,raw,nothing in (('claude',claude(num_turns=1),True),('claude','['+claude(num_turns=1)+']',True),('claude',claude(num_turns=3),False),
                                ('claude',claude(),False),('claude','not JSON',False),
                                ('codex',self.codex(*self.CODEX_NOTICES,*self.CODEX_ANSWER),True),('codex',self.codex(found,*self.CODEX_ANSWER),False),
                                ('codex',self.codex(script,*self.CODEX_ANSWER),False),
                                ('agy',self.turn(),True),('agy',self.turn(search),False)):
            with self.subTest(key=key,raw=raw[:200]): self.assertIs(runtime.looked_nothing_up(key,raw),nothing)

    def test_claude_result_at_the_end_of_a_list_of_messages(self):
        messages=[{'type':'system'},{'type':'result','subtype':'success','is_error':False,'result':'earlier'},{'type':'assistant'},self.CLAUDE,{'type':'system'}]
        self.assertEqual(runtime.parse_result('claude',json.dumps(messages))[0],'whole')
        with self.assertRaises(ValueError): runtime.parse_result('claude',json.dumps(messages[:1]))

    def test_a_dated_name_is_the_model_that_was_asked_for(self):
        for asked,reported,same in (('claude-haiku-5-5','claude-haiku-5-5-20261001',True),('claude-haiku-5-5[1m]','claude-haiku-5-5',True),
                                    ('claude-haiku-5','claude-haiku-5-5',False),('claude-haiku-5-5','claude-haiku-5-5-fast',False),
                                    ('claude-haiku-5-5-20261001','claude-haiku-5-5-20261101',False)):
            with self.subTest(asked=asked,reported=reported): self.assertEqual(runtime.same_model(asked,reported),same)

    def test_claude_partial_or_error_rejected(self):
        for result in ({'type':'assistant','text':'partial'}, {'type':'result','subtype':'success','is_error':True,'result':'oops'}):
            with self.assertRaises(ValueError): runtime.parse_result('claude',json.dumps(result))

    def test_codex_missing_completion_rejected(self):
        raw=json.dumps({'type':'item.completed','item':{'type':'agent_message','text':'partial'}})
        with self.assertRaises(ValueError): runtime.parse_result('codex',raw)
        self.assertEqual(runtime.parse_result('codex',raw+'\n'+json.dumps({'type':'turn.completed'}))[0],'partial')

    CODEX_NOTICES=[{'type':'thread.started','thread_id':'00000000-0000-0000-0000-000000000001'},
        {'type':'item.completed','item':{'id':'item_0','type':'error','message':'Under-development features enabled: synthetic.'}},
        {'type':'item.completed','item':{'id':'item_1','type':'error','message':'Code Mode is unavailable (synthetic notice).'}},
        {'type':'turn.started'}]
    CODEX_ANSWER=[{'type':'item.completed','item':{'id':'item_2','type':'reasoning','text':'thinking'}},
        {'type':'item.completed','item':{'id':'item_3','type':'agent_message','text':'SYNTHETIC ANSWER'}},
        {'type':'turn.completed','usage':{'input_tokens':10,'cached_input_tokens':0,'output_tokens':5}}]

    def codex(self,*events): return '\n'.join(json.dumps(e) for e in events)

    def test_codex_notices_before_turn_are_warnings(self):
        text,reported,warnings=runtime.parse_result('codex',self.codex(*self.CODEX_NOTICES,*self.CODEX_ANSWER))
        self.assertEqual((text,reported),('SYNTHETIC ANSWER',None))
        self.assertEqual(len(warnings),2); self.assertIn('Under-development',warnings[0])

    def test_codex_dropped_connection_or_warning_does_not_lose_a_whole_answer(self):
        dropped={'type':'error','message':'Reconnecting... 1/5'}
        late={'type':'item.completed','item':{'id':'item_9','type':'error','message':'a warning'}}
        text,_,warnings=runtime.parse_result('codex',self.codex(*self.CODEX_NOTICES,dropped,late,*self.CODEX_ANSWER))
        self.assertEqual(text,'SYNTHETIC ANSWER'); self.assertEqual(warnings[2:],['codex: Reconnecting... 1/5','codex: a warning'])
        with self.assertRaisesRegex(ValueError,'missing.*Reconnecting'): runtime.parse_result('codex',self.codex(*self.CODEX_NOTICES,dropped,*self.CODEX_ANSWER[:-1]))
        with self.assertRaisesRegex(ValueError,'Empty'): runtime.parse_result('codex',self.codex(*self.CODEX_NOTICES,dropped,self.CODEX_ANSWER[-1]))

    def test_codex_used_the_web_and_the_last_message_is_the_answer(self):
        script={'id':'item_1','type':'tool_call','tool':'exec'}
        def web(item,action): return {'id':item,'type':'web_search','call_id':'exec-1','query':'synthetic','action':action,'results':[{'type':'text_result','url':'https://example.com/'}]}
        events=[{'type':'item.completed','item':{'id':'item_0','type':'agent_message','text':'I will look that up.','phase':'commentary'}},{'type':'item.started','item':script},
                {'type':'item.started','item':{'id':'item_2','type':'web_search','call_id':'exec-1','query':'','action':{'type':'other'}}},
                {'type':'item.completed','item':web('item_2',{'type':'search','query':'synthetic'})},{'type':'item.completed','item':web('item_3',{'type':'open_page','url':'https://example.com/'})},
                {'type':'item.completed','item':script}]
        self.assertEqual(runtime.parse_result('codex',self.codex(*events,*self.CODEX_ANSWER)),('SYNTHETIC ANSWER',None,[]))

    def test_codex_anything_else_is_a_warning(self):
        other=[{'type':kind,'item':item} for item in ({'id':'i','type':'todo_list','items':[]},{'id':'j','type':'mcp_tool_call','server':'codex','tool':'list_mcp_resources'},
               {'id':'k','type':'tool_call','tool':'something_new'}) for kind in ('item.started','item.updated','item.completed')]
        text,_,warnings=runtime.parse_result('codex',self.codex(*other,*self.CODEX_ANSWER))
        self.assertEqual((text,warnings),('SYNTHETIC ANSWER',['codex: todo_list','codex: mcp_tool_call codex list_mcp_resources','codex: tool_call something_new']))

    def test_codex_notice_without_a_turn_is_no_answer(self):
        for events in (self.CODEX_NOTICES[:3],[*self.CODEX_NOTICES,self.CODEX_ANSWER[-1]],[*self.CODEX_NOTICES,*self.CODEX_ANSWER,self.CODEX_ANSWER[-1]]):
            with self.subTest(events=len(events)), self.assertRaises(ValueError): runtime.parse_result('codex',self.codex(*events))

    def test_codex_failed_turn_rejected(self):
        with self.assertRaises(ValueError): runtime.parse_result('codex',self.codex(*self.CODEX_NOTICES,{'type':'turn.failed','error':{'message':'x'}},*self.CODEX_ANSWER))

    @staticmethod
    def agy(*events): return '\n'.join(json.dumps(e) for e in events)
    INIT={'event':'init','conversation_id':'c-1','init':{'cwd':'/work','model':'gemini-test','permission_mode':'plan','tools':['read_file']}}
    def step(self,step_type,state='DONE',**extra):
        return {'event':'step_update','step_update':dict({'conversation_id':'c-1','step_index':1,'step_type':step_type,'state':state},**extra)}
    def result(self,**extra):
        body={'conversation_id':'c-1','status':'SUCCESS','response':'SYNTHETIC ANSWER','num_turns':1,'duration_seconds':1.5,
              'usage':{'input_tokens':10,'output_tokens':5,'thinking_tokens':0,'cache_read_tokens':0,'total_tokens':15}}
        body.update(extra); return {'event':'result','result':body}
    def turn(self,*middle,**result):
        return self.agy(self.INIT,self.step('user_input'),self.step('agent_response','ACTIVE',text_delta='SYNTHETIC '),
                        *middle,self.step('agent_response',text_delta='ANSWER'),self.result(**result))

    def test_agy_unique_success_required(self):
        self.assertEqual(runtime.parse_result('agy',self.turn()),('SYNTHETIC ANSWER',None,[]))
        raw=self.turn()
        with self.assertRaises(ValueError): runtime.parse_result('agy',raw+'\n'+json.dumps(self.result()))
        with self.assertRaisesRegex(ValueError,'status ERROR'):
            runtime.parse_result('agy',self.agy(self.INIT,self.step('user_input'),self.step('error_message'),
                                               self.result(status='ERROR',response='',error='synthetic failure')))
        with self.assertRaisesRegex(ValueError,'missing'): runtime.parse_result('agy',self.agy(self.INIT,self.step('user_input')))

    def test_agy_used_the_web(self):
        steps=[self.step('tool',state,tool_name=name,tool_info={'name':name}) for name in ('search_web','read_url_content','view_file') for state in ('ACTIVE','DONE')]
        self.assertEqual(runtime.parse_result('agy',self.turn(*steps)),('SYNTHETIC ANSWER',None,[]))

    def test_agy_anything_else_is_a_warning(self):
        middle=[self.step('tool','ACTIVE',tool_name='run_command'),self.step('tool',tool_name='run_command'),self.step('browser_subagent'),{'event':'something_new'}]
        text,_,warnings=runtime.parse_result('agy',self.turn(*middle,denied_actions=[{'action':'command','display_name':'x'}]))
        self.assertEqual((text,warnings),('SYNTHETIC ANSWER',['agy: step run_command','agy: step browser_subagent','agy: denied command']))

    def test_agy_finished_reason_means_incomplete(self):
        for reason in ('print_timeout','interrupted','error','something_new'):
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError,'incomplete'):
                runtime.parse_result('agy',self.turn(finished_reason=reason))

    def test_agy_checkpoint_ok_and_retry_error_step_is_a_warning(self):
        text,reported,warnings=runtime.parse_result('agy',self.turn(self.step('checkpoint'),self.step('error_message')))
        self.assertEqual((text,reported,warnings),('SYNTHETIC ANSWER',None,['agy: step error_message']))


class IsolatedModeTests(unittest.TestCase):
    def test_runs_under_python_isolated_mode_from_elsewhere(self):
        with tempfile.TemporaryDirectory(prefix='brothers-cwd-') as cwd:
            result=subprocess.run([sys.executable,'-I','-B',str(Path(panel.__file__).resolve()),'--help'],
                                  cwd=cwd,capture_output=True,text=True,timeout=30)
        self.assertEqual(result.returncode,0,result.stderr); self.assertIn('doctor',result.stdout)


class RuntimeTests(unittest.TestCase):
    def test_timeout_does_not_wait_for_closed_pipes(self):
        code='import os,time;os.close(1);os.close(2);time.sleep(30)'
        started=time.monotonic()
        rc,out,reason=runtime.execute([sys.executable,'-c',code],'','/tmp',{},.3,lambda:False)
        self.assertEqual(reason,'timed_out'); self.assertLess(time.monotonic()-started,3)

    def test_cancel(self):
        rc,out,reason=runtime.execute([sys.executable,'-c','import time;time.sleep(30)'],'','/tmp',{},5,lambda:True)
        self.assertEqual(reason,'cancelled')

    def test_large_output_bounded(self):
        rc,out,reason=runtime.execute([sys.executable,'-c','print("x"*5000000)'],'','/tmp',{},5,lambda:False)
        self.assertEqual(reason,'output_limit'); self.assertLess(len(out['out']),runtime.LIMIT+65537)

    def test_stdin_not_argv(self):
        rc,out,reason=runtime.execute([sys.executable,'-c','import sys;print(sys.stdin.read())'],'PRIVATE_INPUT','/tmp',{},5,lambda:False)
        self.assertIsNone(reason); self.assertEqual(rc,0); self.assertEqual(out['out'].strip(),'PRIVATE_INPUT')

    def test_unrelated_credentials_and_parent_ipc_removed(self):
        with patch.dict(os.environ,{'ANTHROPIC_AUTH_TOKEN':'SECRET','CHAT_TOKEN':'SECRET','CLAUDECODE':'1','ANTIGRAVITY_CONVERSATION_ID':'PARENT'}):
            env=runtime.child_env('agy')
            for key in ('ANTHROPIC_AUTH_TOKEN','CHAT_TOKEN','CLAUDECODE','ANTIGRAVITY_CONVERSATION_ID'): self.assertNotIn(key,env)

def executable(path, text='#!/bin/sh\nexit 0\n'):
    path=Path(path); path.parent.mkdir(parents=True,exist_ok=True); path.write_text(text); path.chmod(0o700)
    return path


class CliPathTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(prefix='brothers-cli-'); self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name); self.home=self.root/'home'; (self.home/'.claude').mkdir(parents=True)
        self.env=patch.dict(os.environ,{'HOME':str(self.home),'PATH':str(self.root/'sys')})
        self.env.start(); self.addCleanup(self.env.stop)
        for name in runtime.BIN_ENV.values(): os.environ.pop(name,None)

    def test_env_override_wins(self):
        named=executable(self.root/'pkg/claude-9')
        executable(self.home/'.local/bin/claude')
        with patch.dict(os.environ,{'BROTHERS_CLAUDE_BIN':str(named)}):
            self.assertEqual(runtime.find_cli('claude'),str(named))

    def test_env_override_must_be_absolute_executable(self):
        plain=self.root/'plain'; plain.write_text('')
        for value in (str(plain),'relative/claude',str(self.root/'missing')):
            with self.subTest(value=value), patch.dict(os.environ,{'BROTHERS_CLAUDE_BIN':value}):
                with self.assertRaisesRegex(RuntimeError,'BROTHERS_CLAUDE_BIN'): runtime.find_cli('claude')

    def test_local_bin_before_path(self):
        real=executable(self.root/'releases/codex'); (self.home/'.local/bin').mkdir(parents=True)
        (self.home/'.local/bin/codex').symlink_to(real); executable(self.root/'sys/codex')
        self.assertEqual(runtime.find_cli('codex'),str(self.home/'.local/bin/codex'))

    def test_path_fallback_and_missing(self):
        old=executable(self.root/'sys/agy')
        self.assertEqual(runtime.find_cli('agy'),str(old))
        old.unlink()
        with self.assertRaisesRegex(runtime.NotInstalled,'not installed'): runtime.find_cli('agy')


FAKE_CLI = r'''
import json, os, pathlib, re, sys
here, name, args = pathlib.Path(__file__).parent, pathlib.Path(__file__).name, sys.argv[1:]
switches = (here/'switches').read_text().split() if (here/'switches').exists() else []
switches += [s.split(':')[0] for s in switches if s in ('signed-out:'+name, 'fails:'+name)]
def flags(known):
    known = set(known) - {w[5:] for w in switches if w.startswith('drop:')}  # a flag a newer CLI removed
    return [a.split('=')[0] for a in args if a.startswith('-') and a != '-' and a.split('=')[0] not in known]
def submitted(data):
    if 'fails' in switches: print('synthetic failure', file=sys.stderr); sys.exit(3)
    (here/('REQUEST-'+name)).write_text(data)  # a real CLI would have sent a model request here
    hooks = open('.agents/hooks.json').read() if os.path.exists('.agents/hooks.json') else ''
    config = {a: open(a).read() for a in args if a.startswith('/') and os.path.isfile(a)}
    (here/('SEEN-'+name)).write_text(json.dumps({'args': args, 'cwd': os.getcwd(), 'here': os.listdir(), 'files': config, 'hooks': hooks, 'env': dict(os.environ)}))
if name == 'claude' and args == ['auth','status']:
    if 'odd-status' in switches: print('something else'); sys.exit(0)
    print(json.dumps({'loggedIn': 'signed-out' not in switches, 'email': 'person@example.com'})); sys.exit('signed-out' in switches)
if name == 'codex' and args == ['login','status']:
    print('Not logged in' if 'signed-out' in switches else 'Logged in using ChatGPT', file=sys.stderr); sys.exit('signed-out' in switches)
if name == 'agy' and args == ['models']:
    if 'signed-out' in switches: print('not signed in as person@example.com', file=sys.stderr); sys.exit(1)
    print('gemini-4-neon-xhigh\tGemini 4 Neon (XHigh)\ngemini-4-carbon-low\tGemini 4 Carbon (Low)\ngemini-4-carbon-lite\tx'); sys.exit(0)
if name == 'claude':
    unknown = flags({'-p','--model','--safe-mode','--tools','--allowedTools','--strict-mcp-config','--mcp-config','--disable-slash-commands',
                     '--settings','--permission-mode','--no-session-persistence','--output-format','--system-prompt','--effort','--help'})
    if unknown: print("error: unknown option '%s'" % unknown[0], file=sys.stderr); sys.exit(1)
    if '--help' in args: print('Usage: claude [options]'); sys.exit(0)
    data = sys.stdin.read()
    if not data.strip():
        print('Error: Input must be provided either through stdin or as a prompt argument when using --print', file=sys.stderr); sys.exit(1)
    submitted(data); print(json.dumps({'type':'result','subtype':'success','is_error':False,'result':'x'}))
elif name == 'codex':
    if args[-2:] == ['features','list'] or 'features' in args:
        on = {'skip_host_skill_discovery','omit_skill_descriptions','code_mode_host','unified_exec'} | set(s[3:] for s in switches if s.startswith('on:'))
        gone = {s[5:] for s in switches if s.startswith('gone:')}
        asked = [a for a in args if not a.startswith('-') and a not in ('features','list')]
        if gone & set(asked): print('Error: Unknown feature flag', file=sys.stderr); sys.exit(1)
        off = set(args[i+1] for i, a in enumerate(args) if a == '--disable')
        for f in sorted((set(FEATURES)|on) - gone):
            print('%-40s under development  %s' % (f, 'true' if f in on or f not in off else 'false'))
        sys.exit(0)
    if args[:2] == ['debug','prompt-input']:
        text = '<multi_agent_role>x</multi_agent_role>' if 'multi_agent' in switches else 'plain'
        print(json.dumps([{'type':'message','role':'developer','content':[{'type':'input_text','text':text}]}])); sys.exit(0)
    if args == ['exec','--help']: print('Usage: codex exec\n' + ('' if 'older' in switches else '\n      --no-subagents\n          Disable subagent tools')); sys.exit(0)
    unknown = flags({'--ignore-user-config','--ignore-rules','-m',*([] if 'older' in switches else ['--no-subagents']),'-c','-s','--skip-git-repo-check','--ephemeral','--json','-C','--disable','--enable','--help'})
    if unknown: print("error: unexpected argument '%s' found" % unknown[0], file=sys.stderr); sys.exit(2)
    if '--help' in args: print('Usage: codex exec'); sys.exit(0)
    data = sys.stdin.read()
    if not data.strip(): print('No prompt provided via stdin.', file=sys.stderr); sys.exit(1)
    submitted(data)
    print(json.dumps({'type':'item.completed','item':{'type':'agent_message','text':'x'}})); print(json.dumps({'type':'turn.completed'}))
else:
    known = {'--no-server','--input-format','--output-format','--disable-slash-commands','--settings','--add-dir','--model','--mode','--print-timeout','--effort','--help'}
    unknown = flags(known)
    if unknown: print('flags provided but not defined: ' + ' '.join(u[1:] for u in unknown), file=sys.stderr); sys.exit(2)
    if '--help' in args: print('Usage of agy:'); sys.exit(0)
    data = sys.stdin.read()
    if data.strip():
        submitted(data); print(json.dumps({'event':'result','result':{'status':'SUCCESS','response':'x'}})); sys.exit(0)
    print(json.dumps({'event':'result','result':{'status':'ERROR','response':'','finished_reason':'error'}})); sys.exit(1)
'''


class FakeCliCase(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(prefix='brothers-fake-'); self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name); self.bin=self.root/'bin'; home=self.root/'home'; (home/'.codex').mkdir(parents=True)
        env={'HOME':str(home),'CODEX_HOME':str(home/'.codex'),'HTTPS_PROXY':'http://127.0.0.1:9','PATH':str(self.root/'nowhere')}
        (home/'.claude').mkdir(); (home/'.gemini/antigravity-cli').mkdir(parents=True); self.home=home
        for key,variable in runtime.BIN_ENV.items():
            env[variable]=str(executable(self.bin/key,f'#!{sys.executable} -I\nFEATURES = {runtime.FEATURES!r}\n'+FAKE_CLI))
        (self.bin/runtime.CODE_MODE_HELPER).write_text('')
        for name in ('ANTHROPIC_API_KEY','ANTHROPIC_AUTH_TOKEN','CLAUDE_CODE_OAUTH_TOKEN',runtime.AGY_RELAY):
            if name in os.environ:
                patcher=patch.dict(os.environ); patcher.start(); self.addCleanup(patcher.stop); del os.environ[name]
        patcher=patch.dict(os.environ,env); patcher.start(); self.addCleanup(patcher.stop)

    def switch(self,*names): (self.bin/'switches').write_text(' '.join(names))

    def requests(self): return sorted(p.name for p in self.bin.glob('REQUEST-*'))


class EmptyInputPreflightTests(FakeCliCase):
    def test_all_three_accept_real_arguments_without_a_request(self):
        runtime.preflight(BASE)
        self.assertEqual(self.requests(),[])

    def test_removed_flag_is_caught_for_each_cli(self):
        for key,flag in (('claude','--safe-mode'),('codex','--ephemeral'),('agy','--mode')):
            with self.subTest(key=key):
                self.switch('drop:'+flag)
                with self.assertRaisesRegex(RuntimeError,f'{runtime.NAMES[key]}: it is installed, but this version does not take the arguments'):
                    runtime.preflight({key:BASE[key]})
                self.assertEqual(self.requests(),[])

    def test_classifier_on_real_cli_messages(self):
        ok={'claude':(1,'Error: Input must be provided either through stdin or as a prompt argument when using --print\n'),
            'codex':(1,'WARNING: proceeding, even though we could not create PATH aliases\nNo prompt provided via stdin.\n'),
            'agy':(2,'flags provided but not defined: -brothers-arg-check\nUsage of agy:\n')}
        for key,(rc,err) in ok.items():
            self.assertIsNone(runtime.argument_problem(key,rc,{'out':'','err':err},None),key)
        bad={'claude':[(1,"error: unknown option '--safe-mode'\n"),
                       (1,"Warning: Unknown --effort value 'ultra'\nError: Input must be provided either through stdin\n"),
                       (0,'')],
             'codex':[(2,"error: unexpected argument '--ephemeral' found\n"),(1,'Error: Unknown feature flag: x\n'),
                      (1,'Error loading config.toml:\n')],
             'agy':[(2,'flags provided but not defined: -mode -brothers-arg-check\n'),
                    (2,'invalid value "abc" for flag -print-timeout: time: invalid duration "abc"\n'),(0,'')]}
        for key,cases in bad.items():
            for rc,err in cases:
                with self.subTest(key=key,err=err):
                    self.assertTrue(runtime.argument_problem(key,rc,{'out':'','err':err},None))
        self.assertEqual(runtime.argument_problem('claude',None,{'out':'','err':''},'timed_out'),'timed_out')


class CodexPromptCheckTests(FakeCliCase):
    def test_clean_prompt_passes(self):
        runtime.preflight({'codex':BASE['codex']})
        self.assertEqual(self.requests(),[])

    def test_multi_agent_brief_refuses_start(self):
        self.switch('multi_agent')
        with self.assertRaisesRegex(RuntimeError,'multi_agent_role'): runtime.preflight({'codex':BASE['codex']})
        self.assertEqual(self.requests(),[])

    def test_enabled_tool_feature_refuses_start(self):
        self.switch('on:shell_tool')
        with self.assertRaisesRegex(RuntimeError,'tool switches'): runtime.preflight({'codex':BASE['codex']})


AGY_OK='\n'.join(json.dumps(e) for e in [
    {'event':'init','conversation_id':'c-1','init':{'cwd':'/work','model':'gemini-test','permission_mode':'plan','tools':[]}},
    {'event':'result','result':{'conversation_id':'c-1','status':'SUCCESS','response':'SYNTHETIC','num_turns':1}}])


class ProxyTests(FakeCliCase):
    PROXIES={'HTTP_PROXY':'http://host-proxy.invalid:1','HTTPS_PROXY':'http://host-proxy.invalid:1','ALL_PROXY':'socks5://host-proxy.invalid:1',
             'NO_PROXY':'intranet.invalid','http_proxy':'x','https_proxy':'x','all_proxy':'x','no_proxy':'x'}
    RELAY='http://127.0.0.1:4321'

    def member_env(self,key):
        seen={}
        def fake_execute(command,stdin,cwd,env,timeout,cancelled):
            seen.update(env); return 0,{'out':AGY_OK,'err':''},None
        with patch.object(runtime,'execute',side_effect=fake_execute), patch.object(runtime,'codex_gates',side_effect=lambda args,*_: (args,[])):
            try: runtime.run(key,BASE[key],'Synthetic prompt',self.root/'work'/key,10,lambda:False)
            except ValueError: pass
        return seen

    def test_every_member_gets_the_hosts_proxies(self):
        with patch.dict(os.environ,self.PROXIES):
            for key in panel.KEYS:
                with self.subTest(key=key): self.assertEqual({k:v for k,v in self.member_env(key).items() if k in self.PROXIES},self.PROXIES)

    def test_a_relay_the_bot_offers_is_for_agy_alone(self):
        with patch.dict(os.environ,{**self.PROXIES,runtime.AGY_RELAY:self.RELAY}):
            agy=self.member_env('agy')
            self.assertEqual((agy['HTTPS_PROXY'],agy['https_proxy'],agy['NO_PROXY'],agy['no_proxy']),(self.RELAY,self.RELAY,*['localhost,127.0.0.1,::1']*2))
            for key in ('claude','codex'):
                with self.subTest(key=key): self.assertEqual(self.member_env(key)['HTTPS_PROXY'],self.PROXIES['HTTPS_PROXY'])


class MissingThingsTests(FakeCliCase):
    def problems(self): return [f'{key}: {why}' for key,why in runtime.check(BASE)[0].items()]

    def test_ready(self): self.assertEqual(runtime.check(BASE),({},[]))

    def test_every_member_that_is_not_signed_in_is_named_with_what_to_do(self):
        self.switch('signed-out')
        problems=self.problems()
        self.assertEqual([p.split(':')[0] for p in problems],['claude','codex','agy'],problems)
        for problem,command in zip(problems,('claude auth login','codex login','agy login')): self.assertIn(command,problem)
        self.assertNotIn('person@example.com',' '.join(problems)); self.assertEqual(self.requests(),[])

    def test_a_status_that_cannot_be_read_is_not_taken_for_a_login(self):
        self.switch('odd-status')
        self.assertEqual(len(self.problems()),1); self.assertIn('could not be told',self.problems()[0])

    def test_a_key_the_member_really_gets_is_a_login(self):
        self.switch('signed-out')
        with patch.dict(os.environ,{'ANTHROPIC_API_KEY':'made-up'}): self.assertEqual([p.split(':')[0] for p in self.problems()],['codex','agy'])

    def test_codex_with_a_provider_of_the_users_own(self):
        self.switch('signed-out'); config=self.home/'.codex/config.toml'
        def codex(): return [p for p in self.problems() if p.startswith('codex')]
        config.write_text('model_provider="own"\n[model_providers.own]\nname="own"\nbase_url="http://127.0.0.1:9/v1"\n')
        self.assertEqual(codex(),[])
        config.write_text(config.read_text()+'env_key="OWN_KEY"\n')
        with patch.dict(os.environ,{'OWN_KEY':'made-up'}): self.assertIn('OWN_KEY',codex()[0])

    def test_start_stops_before_anybody_is_paid(self):
        self.switch('signed-out')
        d=self.root/'discussion'; panel.write(self.root/'q.md','Synthetic question'); panel.save(self.root/'m.json',BASE)
        with contextlib.redirect_stdout(io.StringIO()):
            panel.cmd_init(SimpleNamespace(dir=str(d),question=str(self.root/'q.md'),members=str(self.root/'m.json')))
        with self.assertRaisesRegex(RuntimeError,'nothing was sent.*none is ready .Claude Code: it is installed, but it is not signed in.*; Codex: .*; Antigravity: '):
            panel.cmd_start(SimpleNamespace(dir=str(d),round='r1',only=None,words=None,member_timeout=10))
        self.assertFalse((d/'r1').exists()); self.assertEqual(self.requests(),[]); self.assertFalse(panel.is_running(d))

    def agy(self,**member): return list(runtime.check({'agy':{'label':'C','name':'x',**member}})[0].values())

    def test_a_model_the_accounts_list_does_not_have(self):
        for member in ({'model':'gemini-4-carbon'},{'model':'gemini-4-carbon','effort':'low'},{'model':'gemini-4-carbon-low'},{'model':'gemini-4-carbon-lite'}):
            with self.subTest(member=member): self.assertEqual(self.agy(**member),[])
        for member in ({'model':'gemini-4-carbon','effort':'high'},{'model':'gemini-4-neon-x'},{'model':'gemini-4'},{'model':'gemini-4-carbon-li'}):
            with self.subTest(member=member):
                (problem,)=self.agy(**member); self.assertIn(member['model'],problem); self.assertIn('does not have',problem)
        self.assertEqual(self.requests(),[])

    def test_agy_without_a_relay_or_proxy_is_noted_by_doctor_and_start(self):
        self.assertEqual(runtime.preflight(BASE)[2],[])
        del os.environ['HTTPS_PROXY']; self.addCleanup(os.environ.pop,'https_proxy',None); os.environ.pop('https_proxy',None)
        left_out,(note,)=runtime.check(BASE)
        self.assertEqual(left_out,{}); self.assertIn('reach Google directly',note); self.assertIn(runtime.AGY_RELAY,note)
        self.assertEqual(runtime.preflight(BASE)[2],[note])
        panel.save(self.root/'m.json',BASE); out=io.StringIO()
        with contextlib.redirect_stdout(out): panel.cmd_doctor(SimpleNamespace(members=str(self.root/'m.json')))
        self.assertIn('Note: '+note,out.getvalue())
        with patch.dict(os.environ,{runtime.AGY_RELAY:'http://127.0.0.1:4321'}): self.assertEqual(runtime.check(BASE),({},[]))

    def test_start_prints_the_notes(self):
        d=self.root/'discussion'; panel.write(self.root/'q.md','Synthetic question'); panel.save(self.root/'m.json',BASE); out=io.StringIO()
        with contextlib.redirect_stdout(out):
            panel.cmd_init(SimpleNamespace(dir=str(d),question=str(self.root/'q.md'),members=str(self.root/'m.json')))
            with patch.object(panel,'preflight',return_value=(list(panel.KEYS),{},['A NOTE'])), patch.object(panel.os,'fork',return_value=1):
                panel.cmd_start(SimpleNamespace(dir=str(d),round='r1',only=None,words=None,member_timeout=10))
        self.assertIn('Note: A NOTE\nAll three are ready: a discussion will run with Claude Code, Codex and Antigravity.\nr1 started',out.getvalue())

    def test_a_cli_not_found(self):
        with patch.dict(os.environ,{'BROTHERS_CLAUDE_BIN':str(self.bin/'nowhere')}): (problem,)=self.problems()
        self.assertIn('BROTHERS_CLAUDE_BIN',problem)

    def test_a_switch_codex_no_longer_has_is_left_out_but_not_the_one_for_commands(self):
        self.switch('gone:goals','gone:omit_skill_descriptions')
        left_out,notes=runtime.check({'codex':BASE['codex']})
        self.assertEqual(left_out,{}); self.assertIn('goals, omit_skill_descriptions',notes[0])
        args,_=runtime.codex_gates(runtime.prepare('codex',BASE['codex'],self.root/'w',10),self.root/'w',lambda:False)
        self.assertNotIn('goals',args); self.assertIn('shell_tool',args); self.assertEqual(args[-1],'-')
        self.switch('gone:shell_tool')
        self.assertIn('cannot be kept off',runtime.check({'codex':BASE['codex']})[0]['codex'])


class PanelOfTwoTests(FakeCliCase):
    def setUp(self):
        super().setUp(); self.d=self.root/'discussion'; panel.write(self.root/'q.md','Synthetic question'); panel.save(self.root/'m.json',BASE)
        with contextlib.redirect_stdout(io.StringIO()): panel.cmd_init(SimpleNamespace(dir=str(self.d),question=str(self.root/'q.md'),members=str(self.root/'m.json')))

    def without(self,*keys):
        for key in keys: self.addCleanup(os.environ.__setitem__,runtime.BIN_ENV[key],os.environ.pop(runtime.BIN_ENV[key]))
    def back(self,key): os.environ[runtime.BIN_ENV[key]]=str(self.bin/key)

    def doctor(self):
        out=io.StringIO(); end=None
        with contextlib.redirect_stdout(out):
            try: panel.cmd_doctor(SimpleNamespace(members=str(self.root/'m.json')))
            except SystemExit as e: end=str(e)
        return out.getvalue().splitlines(),end

    def start(self,rnd,only=None):
        out=io.StringIO()
        with contextlib.redirect_stdout(out): panel.cmd_start(SimpleNamespace(dir=str(self.d),round=rnd,only=only,words=None,member_timeout=30))
        os.wait(); self.assertFalse(panel.is_running(self.d))
        return out.getvalue().splitlines(),{p.name.split('.')[0]:panel.load(p)['status'] for p in sorted((self.d/rnd).glob('*.rc.json'))}

    def prompt(self,rnd,key): return (self.d/'attempts'/panel.load(self.d/rnd/f'{key}.rc.json')['attempt']/key/'prompt.md').read_text()

    LEFT={'claude':'Claude Code is left out: it is not installed (no `claude` in ~/.local/bin or on PATH).',
          'codex':'Codex is left out: it is not installed (no `codex` in ~/.local/bin or on PATH).',
          'agy':'Antigravity is left out: it is not installed (no `agy` in ~/.local/bin or on PATH).'}
    TWO={'claude':'Codex and Antigravity','codex':'Claude Code and Antigravity','agy':'Claude Code and Codex'}

    def test_three_ready(self):
        self.assertEqual((self.doctor()[0][0],self.doctor()[1]),('All three are ready: a discussion will run with Claude Code, Codex and Antigravity.',None))
        said,statuses=self.start('r1'); self.assertEqual(statuses,dict.fromkeys(('agy','claude','codex'),'succeeded')); self.assertNotIn('left out',''.join(said))
        self.assertIn('the other answers',self.prompt('r1','claude')); self.start('r2'); self.assertIn('Review all three answers',self.prompt('r2','agy'))

    def test_any_one_of_the_three_may_be_missing(self):
        for gone in panel.KEYS:
            with self.subTest(gone=gone):
                self.another(); self.without(gone); there=[k for k in panel.KEYS if k!=gone]
                lines,end=self.doctor(); self.assertEqual((lines[:2],end),([self.LEFT[gone],f'Two of three are ready: a discussion will run with {self.TWO[gone]}.'],None))
                said,statuses=self.start('r1'); self.assertEqual(said[:2],lines[:2]); self.assertTrue(said[2].startswith('r1 started'))
                self.assertEqual(statuses,dict.fromkeys(sorted(there),'succeeded'))
                self.assertIn('You do not see the other answer.',self.prompt('r1',there[0]))
                said,statuses=self.start('r2'); self.assertEqual(statuses,dict.fromkeys(sorted(there),'succeeded')); self.assertTrue(said[0].startswith('r2 started'),said)
                self.start('r3')
                for rnd in ('r1','r2','r3'):
                    for key in there:
                        text=self.prompt(rnd,key); self.assertNotRegex(text,r'(?i)\bthree\b|\bother two\b|everybody'); self.assertNotIn(f'Adviser {BASE[gone]["label"]}',text)
                self.assertIn('Review both answers',self.prompt('r2',there[1])); self.assertIn('what you both agree on',self.prompt('r2',there[1]))
                out=self.root/'record.md'
                with contextlib.redirect_stdout(io.StringIO()): panel.cmd_bundle(SimpleNamespace(dir=str(self.d),out=str(out),synthesis=None))
                self.assertIn(f'{runtime.NAMES[gone]} did not take part: it is not installed',out.read_text()); self.assertIn('one independent view fewer',out.read_text())
                self.assertNotIn(BASE[gone]['model'],out.read_text()); self.back(gone)

    def another(self):
        if (self.d/'r1').exists():
            self.d=self.root/f'discussion-{len(list(self.root.glob("discussion*")))}'
            with contextlib.redirect_stdout(io.StringIO()): panel.cmd_init(SimpleNamespace(dir=str(self.d),question=str(self.root/'q.md'),members=str(self.root/'m.json')))

    def test_installed_but_not_signed_in_is_told_apart_and_left_out(self):
        self.switch('signed-out:codex'); lines,end=self.doctor()
        self.assertEqual(lines[:2],['Codex is left out: it is installed, but it is not signed in (exit 1). In a terminal, as the user this runs as: run `codex login`.',
                                    'Two of three are ready: a discussion will run with Claude Code and Antigravity.']); self.assertIsNone(end)
        self.assertEqual(self.start('r1')[1],{'agy':'succeeded','claude':'succeeded'}); self.assertFalse((self.bin/'REQUEST-codex').exists())

    def test_one_ready_is_no_discussion_and_nobody_is_called(self):
        self.without('agy'); self.switch('signed-out:codex'); lines,end=self.doctor()
        self.assertEqual(len(lines),2,lines); self.assertEqual(end,'No discussion can run: it needs two members, and only Claude Code is ready.')
        with patch.object(panel.os,'fork',side_effect=AssertionError), self.assertRaises(RuntimeError) as refused: self.start('r1')
        self.assertEqual(str(refused.exception),'Not started, and nothing was sent to a model: a discussion needs two members, and only Claude Code is ready (Codex: it is installed, but it is not signed in (exit 1). '
            'In a terminal, as the user this runs as: run `codex login`; Antigravity: it is not installed (no `agy` in ~/.local/bin or on PATH)).')
        self.assertEqual(self.requests(),[]); self.assertFalse((self.d/'r1').exists()); self.assertFalse(panel.is_running(self.d))
        self.without('claude','codex'); self.assertEqual(self.doctor()[1],'No discussion can run: it needs two members, and none is ready.')

    def test_one_alone_needs_only_itself_to_be_ready(self):
        self.switch('fails:codex'); self.assertEqual(self.start('r1')[1],{'agy':'succeeded','claude':'succeeded','codex':'failed'})
        self.switch('signed-out:claude'); self.without('agy')
        said,statuses=self.start('r1','codex'); self.assertEqual(statuses,{'agy':'succeeded','claude':'succeeded','codex':'succeeded'}); self.assertEqual(len(said),1,said)
        self.switch('signed-out:codex')
        with self.assertRaisesRegex(RuntimeError,'nothing was sent to a model: Codex belongs to this round .Codex: it is installed, but it is not signed in'): self.start('r1','codex')

    def test_the_rounds_after_the_first_are_the_same_peoples(self):
        self.without('agy'); self.start('r1')
        with self.assertRaisesRegex(ValueError,'Antigravity did not take part in round one'): self.start('r1','agy')
        self.back('agy')
        said,statuses=self.start('r2'); self.assertEqual(statuses,{'claude':'succeeded','codex':'succeeded'})
        with self.assertRaisesRegex(ValueError,'Antigravity did not take part in round one'): self.start('r1','agy')
        self.switch('signed-out:codex')
        with self.assertRaisesRegex(RuntimeError,'Codex belongs to this round'): self.start('r3')
        self.switch(); self.assertEqual(self.start('r1')[1],dict.fromkeys(('agy','claude','codex'),'succeeded'))

    def test_with_two_a_failure_is_said_and_two_failures_are_a_failed_round(self):
        self.without('agy'); out=io.StringIO()
        for switches,expected in (('fails:codex',{'claude':'succeeded','codex':'failed'}),('fails:codex fails:claude',{'claude':'failed','codex':'failed'})):
            with self.subTest(switches=switches):
                self.switch(switches); self.assertEqual(self.start('r1')[1],expected); self.assertEqual(panel.load(self.d/'active.json')['status'],'failed')
                with contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as end: panel.cmd_wait(SimpleNamespace(dir=str(self.d),round='r1',timeout=0))
                self.assertEqual(end.exception.code,2)
                with self.assertRaisesRegex(ValueError,'no complete, unchanged answer'): self.start('r2')
        self.assertRegex(out.getvalue(),r'^A \S+: succeeded; .*\nB \S+: failed; .*\nA \S+: failed; .*\nB \S+: failed; [^\n]*\n$')
        self.switch(); self.assertEqual(self.start('r1')[1],{'claude':'succeeded','codex':'succeeded'})
        self.switch('fails:codex'); self.start('r2'); self.switch(); self.assertEqual(self.start('r2','codex')[1],{'claude':'succeeded','codex':'succeeded'})

    def test_running_one_again_keeps_why_the_third_is_not_there(self):
        self.without('agy'); self.switch('fails:codex'); self.start('r1'); self.switch(); self.start('r1','codex')
        self.assertIn('not installed',panel.load(self.d/'r1/round.json')['left_out']['agy']); self.assertTrue(panel.dependencies(self.d,'r2'))


class ClaudeEffortTests(FakeCliCase):
    def test_effort_always_passed(self):
        for member,expected in ((BASE['claude'],'xhigh'),(dict(BASE['claude'],effort='max'),'max'),
                                ({k:v for k,v in BASE['claude'].items() if k!='effort'},'xhigh')):
            with self.subTest(member=member):
                args=runtime.prepare('claude',member,self.root/'work',10)
                self.assertEqual(args[args.index('--effort')+1],expected)


class MemberRunTests(FakeCliCase):
    def ran(self,key,member=None):
        work=self.root/'discussion/attempts/1'/key
        result=runtime.run(key,member or BASE[key],'the question',work,30,lambda:False)
        self.assertEqual(result,('x',None,[])); self.assertEqual(sorted(p.name for p in work.iterdir()),['stderr.log','stdout.log'])
        return json.loads((self.bin/('SEEN-'+key)).read_text())

    def test_every_member_runs_in_an_empty_directory_that_is_not_the_discussions(self):
        for key in panel.KEYS:
            with self.subTest(key=key):
                seen=self.ran(key)
                self.assertEqual(seen['here'],['.agents'] if key=='agy' else []); self.assertFalse(Path(seen['cwd']).exists())
                self.assertNotIn(str(self.root/'discussion'),json.dumps(seen)); self.assertNotIn('the question',' '.join(seen['args']))

    def test_claude_has_its_two_web_tools_and_no_other(self):
        args=self.ran('claude')['args']
        for option in ('--tools','--allowedTools'): self.assertEqual(args[args.index(option)+1],'WebSearch,WebFetch')
        self.assertEqual(args[args.index('--permission-mode')+1],'dontAsk'); self.assertIn('--strict-mcp-config',args); self.assertIn('--safe-mode',args)

    def codex_config(self,text=None):
        if text is not None: (self.home/'.codex/config.toml').write_text(text)
        args=self.ran('codex')['args']; self.assertEqual(args[:3],['exec','--ignore-user-config','--ignore-rules'])
        return args,runtime.tomllib.loads('\n'.join(args[i+1] for i,a in enumerate(args) if a=='-c'))

    def test_codex_searches_the_web_and_reads_nothing_of_the_persons_configuration(self):
        args,given=self.codex_config('developer_instructions="theirs"\nweb_search="disabled"\n[agents]\nenabled=true\n[mcp_servers.x]\ncommand="x"\n')
        self.assertEqual((given['web_search'],given['approval_policy'],given['project_doc_max_bytes'],given['developer_instructions']),('live','never',0,runtime.SYSTEM))
        self.assertEqual((given['skills'],given['tools']),({'include_instructions':False},{'experimental_request_user_input':{'enabled':False},'update_plan':{'enabled':False}}))
        switched={args[i+1]:a for i,a in enumerate(args) if a in ('--enable','--disable')}
        self.assertEqual((switched['code_mode_host'],switched['shell_tool'],switched['unified_exec'],switched['view_image']),('--enable','--disable','--disable','--disable'))
        self.assertNotIn('mcp_servers',given); self.assertEqual(args[args.index('-s')+1],'read-only')

    def test_codex_is_told_without_sub_agents_the_way_its_version_knows(self):
        args,given=self.codex_config(); self.assertIn('--no-subagents',args); self.assertNotIn('agents.enabled=false',args)
        self.switch('older'); args,given=self.codex_config(); self.assertNotIn('--no-subagents',args); self.assertEqual(given['agents'],{'enabled':False})
        self.assertEqual(runtime.check({'codex':BASE['codex']}),({},[]))

    def test_a_codex_without_its_helper_is_noted(self):
        (self.bin/runtime.CODE_MODE_HELPER).unlink(); left_out,(note,)=runtime.check({'codex':BASE['codex']})
        self.assertEqual(left_out,{}); self.assertIn('may have no web',note)

    def test_codex_keeps_how_the_person_signs_in_and_their_provider(self):
        args,given=self.codex_config('model_provider="own"\ncli_auth_credentials_store="keyring"\n[model_providers.own]\nname="own"\nbase_url="http://127.0.0.1:9/v1"\n'
                                     '[model_providers.other]\nname="other"\nexperimental_bearer_token="MADE-UP-KEY"\n')
        self.assertEqual((given['model_provider'],given['cli_auth_credentials_store']),('own','keyring'))
        self.assertEqual(given['model_providers'],{'own':{'name':'own','base_url':'http://127.0.0.1:9/v1'}}); self.assertNotIn('MADE-UP-KEY',' '.join(args))

    def test_a_providers_key_never_goes_on_the_command_line(self):
        for line in ('experimental_bearer_token="MADE-UP-KEY"','http_headers={x-api-key="MADE-UP-KEY"}','query_params={key="MADE-UP-KEY"}'):
            with self.subTest(line=line):
                (self.home/'.codex/config.toml').write_text(f'model_provider="own"\n[model_providers.own]\nname="own"\n{line}\n')
                problem=runtime.check({'codex':BASE['codex']})[0]['codex']; self.assertIn('env_key',problem); self.assertNotIn('MADE-UP-KEY',problem)

    def test_agy_may_read_the_web_and_nothing_else(self):
        seen=self.ran('agy'); args=seen['args']; rules=json.loads(seen['files'][args[args.index('--settings')+1]])['permissions']
        self.assertEqual(rules['allow'],['read_url(*)',f'read_file({self.home}/.gemini/antigravity-cli/brain)'])
        self.assertEqual(rules['deny'],['write_file(*)','execute_url(*)','command(*)','mcp(*)'])
        self.assertIn('--no-server',args); self.assertEqual(args[args.index('--mode')+1],'accept-edits')
        self.assertTrue(json.loads(seen['hooks'])['brothers-web-only']['enabled'])

    def test_the_members_are_told_that_they_have_the_web(self):
        for text in (runtime.SYSTEM,panel.RULES):
            for word in ('search the web','where','No files'): self.assertIn(word,text)

    def test_agys_effort_is_passed_and_not_said_twice(self):
        member={'label':'C','name':'x','model':'gemini-4-carbon','effort':'low'}
        args=runtime.prepare('agy',member,self.root/'work',10); self.assertEqual(args[args.index('--effort')+1],'low')
        self.assertNotIn('--effort',runtime.prepare('agy',BASE['agy'],self.root/'work',10))
        self.assertEqual(panel.validate_members({**BASE,'agy':member})['agy'],member)
        for model in ('gemini-4-carbon-low','gemini-4-neon-xhigh'):
            with self.subTest(model=model), self.assertRaisesRegex(ValueError,'names its level already'): panel.validate_members({**BASE,'agy':{**member,'model':model}})

    def test_claude_may_not_put_another_model_in_its_place(self):
        self.assertEqual(runtime.child_env('claude')['CLAUDE_CODE_NO_MODEL_FALLBACK'],'1')
        for key in ('codex','agy'): self.assertNotIn('CLAUDE_CODE_NO_MODEL_FALLBACK',runtime.child_env(key))


class WebOnlyHookTests(FakeCliCase):
    def setUp(self):
        super().setUp(); runtime.prepare('agy',BASE['agy'],self.root/'w',10)
        self.command=json.loads((self.root/'w/cwd/.agents/hooks.json').read_text())['brothers-web-only']['PreToolUse'][0]['hooks'][0]['command']
        self.brain=self.home/'.gemini/antigravity-cli/brain'; (self.brain/'c-1').mkdir(parents=True); (self.brain/'c-2').mkdir()

    def ask(self,payload):
        done=subprocess.run(['/bin/sh','-c',self.command],input=payload if isinstance(payload,str) else json.dumps(payload),capture_output=True,text=True,timeout=30)
        self.assertEqual(done.returncode,0,done.stderr); return json.loads(done.stdout)['decision']

    def tool(self,name,conversation='c-1',**args): return self.ask({'toolCall':{'name':name,'args':args},'conversationId':conversation})

    def test_the_web_goes_through_and_nothing_else(self):
        self.assertEqual(self.tool('search_web',query='x'),'auto_approve'); self.assertEqual(self.tool('read_url_content',Url='https://example.com/a'),'auto_approve')
        for name in ('run_command','write_to_file','list_dir','grep_search','call_mcp_tool','invoke_subagent','open_browser_url','something_new'):
            with self.subTest(name=name): self.assertEqual(self.tool(name,Content='x'*2_000_000),'deny')
        for payload in ('','not json','[]','{}'):
            with self.subTest(payload=payload): self.assertEqual(self.ask(payload),'deny')

    def test_only_a_page_this_conversation_fetched_can_be_opened(self):
        page=str(self.brain/'c-1/.system_generated/steps/4/content.md')
        self.assertEqual(self.tool('view_file',AbsolutePath=page),'auto_approve'); self.assertEqual(self.tool('view_file',AbsolutePath='file://'+page),'auto_approve')
        (self.brain/'c-1/link').symlink_to(self.home)
        for path in ('/etc/hostname',str(self.brain/'c-2/x'),str(self.brain/'c-1/../c-2/x'),str(self.brain/'c-1/link/x'),str(self.brain/'c-1x/y'),'relative'):
            with self.subTest(path=path): self.assertEqual(self.tool('view_file',AbsolutePath=path),'deny')
        for conversation in ('','..','.','a/b',None):
            with self.subTest(conversation=conversation): self.assertEqual(self.tool('view_file',conversation,AbsolutePath=str(self.brain/'c-2/x')),'deny')


if __name__=='__main__': unittest.main()
