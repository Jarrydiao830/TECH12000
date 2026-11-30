"""特征提取。

注意事项（来自项目约束，写在代码旁以免遗忘）：
  - 手腕运动不能直接代表躯干姿态。
  - 雷达径向速度不能直接当作垂直速度：这里的下降量只由连续位置估计得出。
  - 点云中心不能直接当作人体质心：这里只使用固件给出的跟踪目标，
    若固件不输出目标高度，雷达候选条件将永远不成立，并在状态里注明。
"""
from __future__ import annotations

import math
from collections import deque
from typing import Optional

from ..config import RadarRuleCfg, WristCfg
from ..models import ImuSample, RadarFrame, RadarTarget


class WristFeatures:
    def __init__(self, cfg: WristCfg):
        self.cfg = cfg
        self._buf: deque[tuple[float, float, float]] = deque()  # (t, |a|, |w|)
        self.accel_mag: Optional[float] = None
        self.gyro_mag: Optional[float] = None
        self.jerk: Optional[float] = None   # d|a|/dt, m/s^3

    def reset(self) -> None:
        self._buf.clear()
        self.accel_mag = self.gyro_mag = self.jerk = None

    def update(self, s: ImuSample) -> None:
        t = s.t_est if s.t_est is not None else s.t_pc
        a = math.sqrt(sum(v * v for v in s.accel))
        g = math.sqrt(sum(v * v for v in s.gyro))
        if self._buf:
            dt = t - self._buf[-1][0]
            self.jerk = (a - self._buf[-1][1]) / dt if dt > 1e-4 else self.jerk
        self.accel_mag, self.gyro_mag = a, g
        self._buf.append((t, a, g))

    def _trim(self, now: float) -> None:
        lim = now - self.cfg.window_s
        while self._buf and self._buf[0][0] < lim:
            self._buf.popleft()

    def candidate(self, now: float) -> Optional[float]:
        """窗口内同时出现(冲击或失重)与高角速度时，返回加速度异常的最近时刻。"""
        self._trim(now)
        if not self._buf:
            return None
        t_acc = None
        gyro_hit = False
        for t, a, g in self._buf:
            if a >= self.cfg.impact_accel_ms2 or a <= self.cfg.freefall_accel_ms2:
                t_acc = t
            if g >= self.cfg.gyro_dps:
                gyro_hit = True
        return t_acc if (t_acc is not None and gyro_hit) else None


class RadarFeatures:
    def __init__(self, cfg: RadarRuleCfg):
        self.cfg = cfg
        self._buf: deque[tuple[float, float]] = deque()  # (t, z)
        self._pts: deque[tuple[float, list]] = deque()   # (t, 点云)，按 points.pool_s 合并估计高度
        self.height: Optional[float] = None
        self.height_drop: Optional[float] = None
        self.in_zone: Optional[bool] = None
        self.has_height = False    # 固件是否实际给出了目标高度
        self.n_points: Optional[int] = None
        self.points_unusable: Optional[str] = None   # 有点云但无法估计高度的原因

    def reset(self) -> None:
        self._buf.clear()
        self._pts.clear()
        self.height = self.height_drop = self.in_zone = None

    def _in_zone(self, tg: RadarTarget) -> bool:
        z = self.cfg.zone
        if z is None:
            return True
        for rng, v in ((z.x, tg.x), (z.y, tg.y)):
            if rng is not None and (v is None or not (rng[0] <= v <= rng[1])):
                return False
        return True

    def update(self, f: RadarFrame) -> None:
        t = f.t_est if f.t_est is not None else f.t_pc
        targets = f.targets
        if not targets and f.points is not None:
            self.n_points = len(f.points)
            pool = self.cfg.points.pool_s
            if pool > 0:
                # 单帧点少、离群点多，高度跳动可达数米（2026-11-30 实测）；合并最近 pool_s 秒的点再估计
                self._pts.append((t, f.points))
                while self._pts and self._pts[0][0] <= t - pool:
                    self._pts.popleft()
                pts = [p for _, ps in self._pts for p in ps]
            else:
                pts = f.points
            pt = self.target_from_points(pts)
            targets = [pt] if pt is not None else []
        # 第一版单人监测：取区域内第一个带高度的目标
        tg = next((x for x in targets if x.z is not None and self._in_zone(x)), None)
        self.in_zone = tg is not None if targets else None
        if tg is None:
            self.height = None
            return
        self.has_height = True
        self.height = tg.z
        self._buf.append((t, tg.z))

    def target_from_points(self, points) -> Optional[RadarTarget]:
        """点云 -> 一个"等效目标"：x/y 取中位数，高度取分位数。规则是未经验证的基线。"""
        pc = self.cfg.points
        if pc.height_axis is None:
            self.points_unusable = "fusion.radar.points.height_axis not configured (set the vertical axis after mounting)"
            return None
        self.points_unusable = None
        pts = [p for p in points if pc.min_snr_db is None or p[4] >= pc.min_snr_db]
        ax = "xyz".index(pc.height_axis)
        if pc.tilt_deg:
            # 俯倾安装：把雷达系 (y 前, z 上) 绕 x 轴转回水平；y 输出为水平前向距离，供区域判断用。
            c, s = math.cos(math.radians(pc.tilt_deg)), math.sin(math.radians(pc.tilt_deg))
            w = [(p[0], p[1] * c + pc.height_sign * p[2] * s,
                  pc.height_offset_m + pc.height_sign * p[2] * c - p[1] * s) for p in pts]
        else:
            w = [(p[0], p[1], pc.height_offset_m + pc.height_sign * p[ax]) for p in pts]
        # 先按监测区域筛点：区域外的移动物体（如 3D 打印机）不参与高度估计
        w = [q for q in w if self._in_zone(RadarTarget(x=q[0], y=q[1], z=q[2]))]
        if len(w) < pc.min_points:
            return None
        hs = sorted(q[2] for q in w)
        h = hs[min(len(hs) - 1, int(pc.percentile * (len(hs) - 1) + 0.5))]
        if pc.max_height_m is not None and h > pc.max_height_m:
            return None
        xs, ys = sorted(q[0] for q in w), sorted(q[1] for q in w)
        mid = len(w) // 2
        return RadarTarget(x=xs[mid], y=ys[mid], z=h)

    def _trim(self, now: float) -> None:
        lim = now - self.cfg.window_s
        while self._buf and self._buf[0][0] < lim:
            self._buf.popleft()

    def candidate(self, now: float) -> Optional[float]:
        """窗口内高度下降量达到阈值时，返回最低点时刻。"""
        self._trim(now)
        if len(self._buf) < self.cfg.min_track_frames:
            self.height_drop = None
            return None
        t_last, z_last = self._buf[-1]
        z_max = max(z for _, z in self._buf)
        self.height_drop = z_max - z_last
        return t_last if self.height_drop >= self.cfg.height_drop_m else None
