"""融合状态机（第一版基线规则，可解释，但【尚未经实验验证】）。

  Initializing --数据源全部新鲜并稳定--> Ready
  Ready        --手环或雷达任一候选------> Suspected Fall
  Suspected    --两路候选在 coincidence_s 内吻合--> Triggered（锁定，直到人工复位）
  Suspected    --超时无新证据------------> Ready
  Ready/Suspected --雷达高度从直立降到低位，且手环之后连续静止 still_s 秒--> Triggered（倒地不动，不需要冲击）
  任意(除Triggered) --必需数据源过期/断联--> Fault --恢复并稳定--> Ready

仅手环剧烈运动最多到 Suspected，不会单独触发。
"两路候选时间吻合"只是起点基线，不代表已验证算法；需用挥手、洗头、弯腰、
蹲下、坐下、捡东西等动作的实录数据通过离线回放评估误报/漏报/提前量后再迭代。
"""
from __future__ import annotations

from typing import Optional

from ..config import FusionCfg
from ..models import ImuSample, RadarFrame, SystemState
from .features import RadarFeatures, WristFeatures


class FusionStateMachine:
    def __init__(self, cfg: FusionCfg):
        self.cfg = cfg
        self.wrist = WristFeatures(cfg.wrist)
        self.radar = RadarFeatures(cfg.radar)
        self.state = SystemState.INITIALIZING
        self.reason = "startup"
        self._last_evidence: Optional[float] = None
        self.trigger_detail: dict = {}
        self._lying_reset()

    def _lying_reset(self) -> None:
        self._last_upright_t: Optional[float] = None   # 雷达最后一次看到直立高度的时刻
        self.lying_since: Optional[float] = None        # 判定"倒下到低位"的时刻；起身后清除
        self._wrist_last_move_t: Optional[float] = None
        self._wrist_seen = False

    def wrist_still_s(self, now: float) -> Optional[float]:
        if not self._wrist_seen:
            return None
        return now - self._wrist_last_move_t if self._wrist_last_move_t is not None else None

    def reset(self) -> None:
        self.wrist.reset()
        self.radar.reset()
        self.state = SystemState.INITIALIZING
        self.reason = "reset"
        self._last_evidence = None
        self.trigger_detail = {}
        self._lying_reset()

    def on_imu(self, s: ImuSample) -> None:
        self.wrist.update(s)
        c = self.cfg.lying_still
        t = s.t_est if s.t_est is not None else s.t_pc
        moving = (self.wrist.gyro_mag >= c.still_gyro_dps
                  or abs(self.wrist.accel_mag - 9.80665) >= c.still_accel_dev_ms2)
        if moving or not self._wrist_seen:
            self._wrist_last_move_t = t
        self._wrist_seen = True

    def on_radar(self, f: RadarFrame) -> None:
        self.radar.update(f)
        h = self.radar.height
        if h is None:
            return          # 人静止时 Tracking 固件不出点：保持上一次的判断
        c = self.cfg.lying_still
        t = f.t_est if f.t_est is not None else f.t_pc
        if h >= c.upright_m:
            self._last_upright_t, self.lying_since = t, None
        elif (h <= c.lying_m and self.lying_since is None and self._last_upright_t is not None
              and t - self._last_upright_t <= c.drop_s):
            self.lying_since = t

    def _set(self, state: SystemState, reason: str, out: list) -> None:
        if state is not self.state:
            out.append((self.state, state, reason))
            self.state, self.reason = state, reason

    def step(self, now: float, sources_fresh: bool, settled: bool, fault_reason: str = "") -> list:
        """推进状态机，返回本步发生的转移列表 [(from, to, reason), ...]。"""
        out: list = []
        S = SystemState
        if self.state is S.TRIGGERED:
            return out   # 锁定：只有人工复位能离开
        if self.state in (S.INITIALIZING, S.FAULT):
            if settled:
                self._set(S.READY, "data sources OK", out)
            elif not sources_fresh and fault_reason:
                self._set(S.FAULT, fault_reason, out)
            if self.state is not S.READY:
                return out
        if not sources_fresh:
            self._set(S.FAULT, fault_reason or "stale data", out)
            return out

        c = self.cfg.lying_still
        still = self.wrist_still_s(now)
        if (c.enabled and self.lying_since is not None and now - self.lying_since >= c.still_s
                and still is not None and still >= c.still_s):
            self.trigger_detail = {
                "rule": "lying_still_after_drop",
                "validated": False,
                "lying_since_t": self.lying_since,
                "wrist_still_s": round(still, 1),
            }
            self._set(S.TRIGGERED, f"lying low and wristband still for {c.still_s:.0f} s after a drop", out)
            return out

        wc = self.wrist.candidate(now)
        rc = self.radar.candidate(now)
        if wc is not None or rc is not None:
            self._last_evidence = now
            if self.state is S.READY:
                which = "wristband+radar" if (wc is not None and rc is not None) else ("wristband" if wc is not None else "radar")
                self._set(S.SUSPECTED_FALL, f"abnormal features from {which}", out)
        if self.state is S.SUSPECTED_FALL:
            if wc is not None and rc is not None and abs(wc - rc) <= self.cfg.coincidence_s:
                self.trigger_detail = {
                    "rule": "baseline_wrist_and_radar_coincidence",
                    "validated": False,
                    "wrist_candidate_t": wc,
                    "radar_candidate_t": rc,
                    "radar_height_drop_m": self.radar.height_drop,
                }
                self._set(S.TRIGGERED, "wristband and radar candidates coincide within the window (baseline rule)", out)
            elif self._last_evidence is None or now - self._last_evidence > self.cfg.suspect_timeout_s:
                self._set(S.READY, "suspected state timed out, no further evidence", out)
        return out

    def features_snapshot(self) -> dict:
        r = lambda v: None if v is None else round(v, 3)
        return {
            "wrist": {"accel_mag": r(self.wrist.accel_mag), "gyro_mag": r(self.wrist.gyro_mag),
                      "jerk": r(self.wrist.jerk)},
            "radar": {"height": r(self.radar.height), "height_drop": r(self.radar.height_drop),
                      "in_zone": self.radar.in_zone, "has_height": self.radar.has_height,
                      "n_points": self.radar.n_points, "points_unusable": self.radar.points_unusable},
            "lying_still": {"lying": self.lying_since is not None},
        }
