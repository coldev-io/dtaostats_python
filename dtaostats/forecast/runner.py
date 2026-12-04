"""The forecast runs beside the block loop.

One run at a time: when none is running, the next one starts from the newest block written. Its two default-path
scenarios (publish.SCENARIOS: root = miners_hold, root_miner = miners_sell) run in child processes, SIM_WORKERS at a
time, each one pass over the longest horizon that reports every shorter horizon on the way, FORECAST_STEP blocks per
step (chain_run). The loop calls Forecast.complete before it writes a block, Forecast.after_write after it, and
Forecast.poll on every pass. complete returns at once while a finished run fits the block; when none does (a cold
start, or the last run stale), it waits for one, so the loop never writes a file without the whole forecast.
after_write and poll return at once. One INFO line when a run starts and one when it finishes; a horizon every
scenario has reached is a DEBUG line.
"""

import inspect
import functools
import logging
import multiprocessing
import os
import queue
import signal
import time

from ..chain import forecast as chain
from ..rpc import Stopped
from . import adapter, publish, state

log = logging.getLogger("dtaostats")

RETRY_SECONDS = 300  # after a failed run, the wait before the next one starts
STOP_SECONDS = 5.0  # at a stop, the wait for each child after it is told to end
CHILD_NICE = 10  # the children's lower priority: the block loop is served first
WAIT_POLL_SECONDS = 0.2  # Forecast.complete: the look at the children while the files wait for a run


def step_arguments(step_k):
    """The keyword arguments that carry FORECAST_STEP to the forecast: none for 1 (the exact engine, called as
    today), else step_k."""
    return {} if step_k == 1 else {"step_k": step_k}


def chain_run(parent, scenario, horizons, checkpoint=None, step_k=1):
    """The chain forecast (dtaostats.chain.forecast.forecast), with step_k handed to its run_scenario only when it
    is not 1. With 1 the call is today's, unchanged. Else, when forecast() itself takes step_k, it gets it; when it
    does not, forecast() looks run_scenario up in its module at each call, so this call sets that name to
    run_scenario with step_k bound, and puts it back after. It runs in a child process of its own (one scenario,
    its own interpreter), so nothing else sees the change. An engine whose run_scenario has no step_k fails the run
    with a TypeError naming step_k (one ERROR line, as any failed run)."""
    step = step_arguments(step_k)
    if not step:
        return chain.forecast(parent, scenario, horizons, checkpoint=checkpoint)
    if "step_k" in inspect.signature(chain.forecast).parameters:
        return chain.forecast(parent, scenario, horizons, checkpoint=checkpoint, **step)
    original = chain.run_scenario
    chain.run_scenario = functools.partial(original, **step)
    try:
        return chain.forecast(parent, scenario, horizons, checkpoint=checkpoint)
    finally:
        chain.run_scenario = original


def _child(forecast, parent, scenario, horizons, messages, step_k=1):
    """One scenario of one run, in its own process. Sends ("horizon", ...) each time the pass reaches a horizon,
    then ("done", ...) or ("failed", ...). step_k reaches the forecast only when it is not 1 (step_arguments)."""
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # the parent ends its children itself
    try:
        os.nice(CHILD_NICE)
    except OSError:
        pass
    try:
        def reached(horizon, cells, root_sell):
            messages.put(("horizon", scenario, horizon, cells, root_sell))

        result = forecast(parent, scenario, horizons, checkpoint=reached, **step_arguments(step_k))
        messages.put(("done", scenario, publish.kept(result, scenario, horizons)))
    except Exception as error:  # the parent logs it; any other exit shows as the process's exit code
        messages.put(("failed", scenario, f"{type(error).__name__}: {error}"))


class Runner:
    """One run at a time, its scenarios in child processes (the "spawn" start: a fresh interpreter each).
    scenarios: the chain scenarios a run computes (publish.SCENARIOS on the default path)."""

    def __init__(self, horizons, workers, forecast=chain_run, clock=time.monotonic, start_method="spawn", step_k=1,
                 scenarios=publish.SCENARIOS):
        self.horizons = tuple(horizons)
        self.workers = workers
        self.forecast = forecast  # a module-level function: the child imports it by name
        self.clock = clock
        self.context = multiprocessing.get_context(start_method)
        self.step_k = step_k
        self.scenarios = tuple(scenarios)
        self.run = None  # the run in progress (publish.Run), or None
        self.retry_at = None
        self._clear()

    def _clear(self):
        self.run, self.parent, self.messages = None, None, None
        self.waiting, self.procs, self.done, self.started = [], {}, set(), None

    @property
    def ready(self):
        """No run in progress, and no failed run's wait still running."""
        return self.run is None and (self.retry_at is None or self.clock() >= self.retry_at)

    def start(self, parent, registered):
        """Start a run from the decoded parent block (adapter.parent); returns once its children are started."""
        self.run = publish.Run(block=parent["number"], horizons=self.horizons, registered=registered,
                               step_k=self.step_k)
        self.parent = parent
        self.messages = self.context.Queue()
        self.waiting = list(self.scenarios)
        self.started = self.clock()
        log.info("forecast start block=%d scenarios=%s workers=%d horizons=%s step=%d", self.run.block,
                 ",".join(self.scenarios), self.workers, ",".join(map(str, self.horizons)), self.step_k)
        self._launch()

    def _launch(self):
        while self.waiting and len(self.procs) < self.workers:
            scenario = self.waiting.pop(0)
            proc = self.context.Process(target=_child, name=f"forecast-{scenario}", daemon=True,
                                        args=(self.forecast, self.parent, scenario, self.horizons, self.messages,
                                              self.step_k))
            proc.start()
            self.procs[scenario] = proc

    def _drain(self):
        while True:
            try:
                yield self.messages.get_nowait()
            except queue.Empty:
                return

    def poll(self):
        """Take every message the children sent; start the next scenario when a worker is free. Returns the run
        when it finished at this call, else None. A failed scenario ends the run (one ERROR line), and the next run
        waits RETRY_SECONDS."""
        if self.run is None:
            return None
        ended = [scenario for scenario, proc in self.procs.items() if not proc.is_alive()]  # before the drain
        failure = None
        for kind, scenario, *rest in self._drain():
            if kind == "horizon":
                before = self.run.reached()
                publish.record_horizon(self.run, scenario, *rest)
                for horizon in self.run.reached()[len(before):]:
                    log.debug("forecast block=%d horizon=%d every scenario reached s=%.1f", self.run.block, horizon,
                              self.clock() - self.started)
            elif kind == "done":
                publish.record_result(self.run, scenario, rest[0])
                self.done.add(scenario)
            else:
                failure = failure or f"{scenario}: {rest[0]}"
        for scenario in ended:
            proc = self.procs.pop(scenario)
            proc.join()
            if scenario not in self.done and failure is None:
                failure = f"{scenario}: its process ended (exit code {proc.exitcode}) with no result"
        if failure is not None:
            log.error("forecast failed block=%d after %.1f s: %s; the last finished forecast stays; next run in %d s",
                      self.run.block, self.clock() - self.started, failure, RETRY_SECONDS)
            self.stop()
            self.retry_at = self.clock() + RETRY_SECONDS
            return None
        self._launch()
        if len(self.done) < len(self.scenarios) or self.procs:
            return None
        run = self.run
        run.finished = True
        run.seconds = self.clock() - self.started
        log.info("forecast done block=%d scenarios=%s s=%.1f", run.block, ",".join(self.scenarios), run.seconds)
        self.stop()
        return run

    def stop(self):
        """End every child (terminate, then wait at most STOP_SECONDS each) and drop the run in progress."""
        for proc in self.procs.values():
            if proc.is_alive():
                proc.terminate()
        for proc in self.procs.values():
            proc.join(STOP_SECONDS)
            if proc.is_alive():
                proc.kill()
                proc.join(STOP_SECONDS)
        if self.messages is not None:
            self.messages.close()
        self._clear()


class Forecast:
    """The block loop's one handle on the forecast: the newest finished run (loaded from OUT_DIR/state at start) and
    the runner. A fault in a run in progress never stops the block loop: it logs one traceback and the run is
    dropped."""

    def __init__(self, settings, forecast=chain_run, clock=time.monotonic, sleep=time.sleep):
        self.horizons = tuple(settings.horizons)
        self.step_k = settings.forecast_step
        self.out_dir = settings.out_dir
        self.runner = Runner(self.horizons, settings.sim_workers, forecast, clock, step_k=self.step_k)
        self.sleep = sleep
        self.finished = state.load(self.out_dir, self.horizons, self.step_k)

    def poll(self):
        try:
            run = self.runner.poll()
            if run is not None:
                self.finished = run
                state.save(self.out_dir, run)
        except Exception:
            log.exception("forecast fault; the block files go on, the run is dropped")
            self.runner.stop()

    def view(self, block):
        """What the block file at `block` shows (publish.view)."""
        self.poll()
        if self.finished is not None and block - self.finished.block > publish.STALE_BLOCKS:
            log.info("forecast from block %d is %d blocks old, more than %d: no longer shown", self.finished.block,
                     block - self.finished.block, publish.STALE_BLOCKS)
            self.finished = None
        return publish.view(self.finished, block, self.horizons, self.step_k)

    def complete(self, snapshot, stop=None):
        """The view of the block file at snapshot.block, always with a whole run. When no finished run fits the
        block (a cold start, or the last run stale), one INFO line, a run starts from this block (unless one is
        going: then that one), and this call waits for a run to finish, looking every WAIT_POLL_SECONDS; a failed run
        is retried after RETRY_SECONDS, as always. A set `stop` ends the wait with rpc.Stopped: no file is written."""
        view = self.view(snapshot.block)
        if view.complete:
            return view
        log.info("no finished forecast fits block %d: its files wait for a run to finish", snapshot.block)
        while True:
            if self.runner.run is None and self.runner.ready:
                self.runner.start(adapter.parent(snapshot), adapter.registered(snapshot))
            if stop is not None and stop.is_set():
                raise Stopped()
            self.sleep(WAIT_POLL_SECONDS)
            view = self.view(snapshot.block)
            if view.complete:
                return view

    def after_write(self, snapshot):
        """When no run is in progress: start one from this block, the newest written."""
        self.poll()
        try:
            if self.runner.ready:
                self.runner.start(adapter.parent(snapshot), adapter.registered(snapshot))
        except Exception:
            log.exception("forecast fault; the block files go on, the run is dropped")
            self.runner.stop()

    def stop(self):
        self.runner.stop()
