"""Weekly signal, execution and fixed-horizon label timing.

This implements ``docs/time_and_execution_contract.md`` and the timing literals of
``equity_research.config`` (``TimingConvention``: ``after_regular_close`` /
``next_regular_session_open``; ``RebalanceRule``: ``final_regular_session_of_week``;
``PrimaryTargetSpec.horizon_sessions``). Only timestamps are produced: there are no
prices, returns or label values here.

The timeline of one weekly observation (all strictly checked):

    signal_boundary  <=  decision_timestamp  <  execution_timestamp == label_start  <  label_end

* ``signal_boundary`` is the actual regular close of the week's final session. It is the
  *earliest* moment a signal may be formed. It does **not** imply that closing prices or
  any other data have arrived: every input must separately pass
  ``availability.is_available`` against the decision timestamp.
* ``decision_timestamp`` is supplied explicitly by the caller (for example "18:30 ET after
  the vendor's EOD file lands"). It is never defaulted to the close.
* ``execution_timestamp`` is the regular open of the next session after the signal session.
* ``label_end`` is the regular open of the session ``horizon_sessions`` sessions after the
  execution session. It counts sessions, not calendar days, and is independent of when the
  next weekly rebalance happens.
"""

from dataclasses import dataclass
from datetime import date, datetime

from equity_research.calendar.errors import TimingViolationError, UnscheduledClosureError
from equity_research.calendar.exchange_calendar import SessionCalendar, week_start
from equity_research.calendar.instants import require_date, utc_instant
from equity_research.calendar.sessions import TradingSession
from equity_research.config import PrimaryTargetSpec


def _require_session(value: object, *, name: str) -> None:
    if not isinstance(value, TradingSession):
        raise TypeError(f"{name} must be a TradingSession, got {type(value).__name__}")


def require_execution_after_decision(
    decision_timestamp: datetime, execution_timestamp: datetime
) -> None:
    """Raise ``TimingViolationError`` unless execution is strictly after the decision."""
    decision = utc_instant(decision_timestamp, name="decision_timestamp")
    execution = utc_instant(execution_timestamp, name="execution_timestamp")
    if not decision < execution:
        raise TimingViolationError(
            f"execution {execution.isoformat()} must be strictly after decision "
            f"{decision.isoformat()}"
        )


@dataclass(frozen=True, slots=True)
class WeeklySignal:
    """The signal session of one calendar week: the week's final regular session."""

    week_start: date
    signal_session: TradingSession

    def __post_init__(self) -> None:
        require_date(self.week_start, name="week_start")
        _require_session(self.signal_session, name="signal_session")
        if week_start(self.signal_session.session_date) != self.week_start:
            raise TimingViolationError(
                f"signal session {self.signal_session.session_date} is not in the week "
                f"starting {self.week_start}"
            )

    @property
    def signal_boundary(self) -> datetime:
        """The signal session's actual regular close: the earliest decision timestamp."""
        return self.signal_session.regular_close


def weekly_signal(calendar: SessionCalendar, day_in_week: date) -> WeeklySignal | None:
    """The signal for the Monday-Sunday week containing ``day_in_week``.

    Returns ``None`` for a week with no regular session (no signal is generated). Raises
    ``PartialWeekError`` if the week is not fully covered and ``UnscheduledClosureError``
    if the week's final scheduled session was closed unexpectedly.
    """
    final = calendar.final_session_of_week(day_in_week)
    if final is None:
        return None
    return WeeklySignal(week_start=week_start(day_in_week), signal_session=final)


@dataclass(frozen=True, slots=True)
class ObservationTiming:
    """Timestamps of one weekly observation, from signal boundary to label end.

    **Intrinsic guarantees** are checked on every construction, including direct
    construction:
    * all timestamps are aware UTC instants (sessions validate their own);
    * ``signal_boundary <= decision_timestamp < execution_timestamp``;
    * ``execution_timestamp == label_start_timestamp``, structurally: both are the
      execution session's open;
    * ``label_start_timestamp < label_end_timestamp``;
    * signal date < execution date < label-end date; ``horizon_sessions`` is a positive int.

    **Calendar-dependent guarantees** are established only by the factories
    ``observation_timing`` / ``weekly_observation_timing``. A directly constructed instance
    does not have them:
    * the signal session is the calendar's final session of its week, with resolved
      scheduling provenance;
    * ``execution_session`` is the session immediately after the signal session;
    * ``label_end_session`` is exactly ``horizon_sessions`` sessions after the execution
      session.
    """

    signal: WeeklySignal
    decision_timestamp: datetime
    execution_session: TradingSession
    horizon_sessions: int
    label_end_session: TradingSession

    def __post_init__(self) -> None:
        if not isinstance(self.signal, WeeklySignal):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise TypeError(f"signal must be a WeeklySignal, got {type(self.signal).__name__}")
        _require_session(self.execution_session, name="execution_session")
        _require_session(self.label_end_session, name="label_end_session")
        decision = utc_instant(self.decision_timestamp, name="decision_timestamp")
        object.__setattr__(self, "decision_timestamp", decision)
        horizon = self.horizon_sessions
        if isinstance(horizon, bool) or not isinstance(horizon, int) or horizon < 1:  # pyright: ignore[reportUnnecessaryIsInstance]
            raise TimingViolationError(f"horizon_sessions must be a positive int, got {horizon!r}")
        if decision < self.signal.signal_boundary:
            raise TimingViolationError(
                f"decision {decision.isoformat()} precedes the signal session's regular close "
                f"{self.signal.signal_boundary.isoformat()}"
            )
        if not self.execution_session.session_date > self.signal.signal_session.session_date:
            raise TimingViolationError("execution session must be after the signal session")
        require_execution_after_decision(decision, self.execution_timestamp)
        if not self.label_end_session.session_date > self.execution_session.session_date:
            raise TimingViolationError("label end session must be after the execution session")
        if not self.label_start_timestamp < self.label_end_timestamp:
            raise TimingViolationError("label start must strictly precede label end")

    @property
    def signal_session(self) -> TradingSession:
        return self.signal.signal_session

    @property
    def signal_boundary(self) -> datetime:
        return self.signal.signal_boundary

    @property
    def execution_timestamp(self) -> datetime:
        """Regular open of the execution session: the earliest permitted fill."""
        return self.execution_session.regular_open

    @property
    def label_start_timestamp(self) -> datetime:
        """Equal to ``execution_timestamp`` by definition of the primary label."""
        return self.execution_session.regular_open

    @property
    def label_end_timestamp(self) -> datetime:
        """Regular open of the session ``horizon_sessions`` after the execution session."""
        return self.label_end_session.regular_open


def observation_timing(
    calendar: SessionCalendar,
    signal: WeeklySignal,
    decision_timestamp: datetime,
    target: PrimaryTargetSpec,
) -> ObservationTiming:
    """Execution and label timing for ``signal`` decided at ``decision_timestamp``.

    Raises:
        TimingViolationError: the decision is before the signal session's close; the signal
            is not the calendar's final session of its week; or the decision is at or after
            the next session's open. A missed execution is invalid; it is never
            rescheduled (``docs/research_contract_amendments.md``, amendment C).
        UnresolvedScheduleError: the week's scheduling cannot be established, or an
            unscheduled closure lies between the signal session and the realized next
            session, so the intended execution session did not trade (amendment B).
            Unscheduled closures *after* execution, inside the label window, are not an
            error: the label counts realized sessions.
        InsufficientCoverageError: the execution or label-end session is beyond coverage.
    """
    decision = utc_instant(decision_timestamp, name="decision_timestamp")
    if decision < signal.signal_boundary:
        raise TimingViolationError(
            f"decision {decision.isoformat()} precedes the signal session's regular close "
            f"{signal.signal_boundary.isoformat()}"
        )
    signal_session = signal.signal_session
    if calendar.final_session_of_week(signal.week_start) != signal_session:
        raise TimingViolationError(
            f"signal session {signal_session.session_date} is not this calendar's final "
            f"session of the week starting {signal.week_start}"
        )
    execution_session = calendar.next_session(signal_session.session_date)
    skipped = sorted(
        d
        for d in calendar.unscheduled_closures
        if signal_session.session_date < d < execution_session.session_date
    )
    if skipped:
        # The schedule known at the decision named an earlier execution session. Moving the
        # execution to the next *realized* session would use hindsight (amendment B).
        raise UnscheduledClosureError(
            f"unscheduled closure(s) {skipped} between signal session "
            f"{signal_session.session_date} and realized next session "
            f"{execution_session.session_date}; the intended execution is not shifted"
        )
    if not decision < execution_session.regular_open:
        raise TimingViolationError(
            f"decision {decision.isoformat()} is not before the next session's open "
            f"{execution_session.regular_open.isoformat()}; the observation is invalid and "
            "is not rescheduled"
        )
    label_end_session = calendar.shift(execution_session.session_date, target.horizon_sessions)
    return ObservationTiming(
        signal=signal,
        decision_timestamp=decision,
        execution_session=execution_session,
        horizon_sessions=target.horizon_sessions,
        label_end_session=label_end_session,
    )


def weekly_observation_timing(
    calendar: SessionCalendar,
    day_in_week: date,
    decision_timestamp: datetime,
    target: PrimaryTargetSpec,
) -> ObservationTiming | None:
    """``weekly_signal`` followed by ``observation_timing``. ``None`` for an empty week."""
    signal = weekly_signal(calendar, day_in_week)
    if signal is None:
        return None
    return observation_timing(calendar, signal, decision_timestamp, target)
