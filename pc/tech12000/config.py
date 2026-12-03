"""配置加载：default.yaml + 可选 local.yaml 覆盖，pydantic 校验。"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Literal, Optional

import yaml
from pydantic import BaseModel, ConfigDict, model_validator


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SourceCfg(_M):
    driver: str = "sim"
    port: Optional[str] = None
    baud: int = 921600
    stale_timeout_s: float = 1.0


class SourcesCfg(_M):
    wristband: SourceCfg = SourceCfg(stale_timeout_s=0.5)
    radar: SourceCfg = SourceCfg()
    required: list[Literal["wristband", "radar"]] = ["wristband", "radar"]


class ServoCfg(_M):
    driver: str = "sim"
    port: Optional[str] = None
    channel: Optional[int] = None
    pulse_min_us: int = 500
    pulse_max_us: int = 2500
    home_pulse_us: Optional[int] = None
    release_pulse_us: Optional[int] = None
    demo_pulse_us: Optional[int] = None
    move_time_ms: Optional[int] = None


class LedCfg(_M):
    driver: str = "sim"


class ActuatorsCfg(_M):
    servo: ServoCfg = ServoCfg()
    led: LedCfg = LedCfg()


class WristCfg(_M):
    window_s: float = 0.6
    impact_accel_ms2: float = 25.0
    freefall_accel_ms2: float = 4.0
    gyro_dps: float = 200.0


class ZoneCfg(_M):
    x: Optional[tuple[float, float]] = None
    y: Optional[tuple[float, float]] = None


class RadarPointsCfg(_M):
    """从点云估计"目标高度"的基线做法（固件不给跟踪目标时使用）。全部为占位值，未标定。"""
    height_axis: Optional[Literal["x", "y", "z"]] = None   # 雷达坐标系里哪根轴是竖直方向；null = 不估计高度
    height_sign: Literal[1, -1] = 1                        # 该轴正方向朝上为 1，朝下为 -1
    height_offset_m: float = 0.0                           # 雷达安装高度：高度 = offset + sign * 轴坐标
    # 雷达向下俯倾的角度（度，绕 x 轴；向下为正）。非 0 时要求 height_axis=z（y 朝前、z 朝上）：
    #   高度 = offset + sign*(z·cosθ) − y·sinθ，水平前向距离 = y·cosθ + sign*z·sinθ
    tilt_deg: float = 0.0
    pool_s: float = 0.0                                    # 合并最近这么多秒的点再估计；0 = 只用当前帧
    min_points: int = 3                                    # 参与估计的点（区域内）至少这么多才估计
    percentile: float = 0.9                                # 取高度分位数（抗离群点）
    min_snr_db: Optional[float] = None
    # 估计高度高于此值视为离群（反射/杂点），整帧不用；null = 不限制。
    # 2026-11-30 浴室实测：站立时偶有 2.9–3.5 m 的尖峰，随后回落即被当成"高度骤降"。
    max_height_m: Optional[float] = None

    @model_validator(mode="after")
    def _tilt_needs_z(self):
        if self.tilt_deg and self.height_axis != "z":
            raise ValueError("fusion.radar.points.tilt_deg requires height_axis: z (y forward, z up)")
        return self


class RadarRuleCfg(_M):
    window_s: float = 1.0
    height_drop_m: float = 0.5
    min_track_frames: int = 5
    zone: Optional[ZoneCfg] = None
    points: RadarPointsCfg = RadarPointsCfg()


class LyingStillCfg(_M):
    """倒地后长时间不动：雷达高度从直立降到低位后，手环持续静止 still_s 秒即触发（不需要冲击）。"""
    enabled: bool = False          # 未验证，默认关闭
    upright_m: float = 1.0          # 雷达高度 ≥ 此值视为直立；也用来清除"倒地"标记
    lying_m: float = 0.6            # 雷达高度 ≤ 此值视为低位（躺/深蹲）
    drop_s: float = 5.0             # 从最后一次直立到低位不超过这么久，才算"倒下"（排除人走出视场）
    still_s: float = 20.0           # 倒下后手环连续静止这么久则触发
    still_gyro_dps: float = 30.0    # 手环 |w| 低于此值视为静止
    still_accel_dev_ms2: float = 2.0  # 且 | |a| − g | 低于此值


class FusionCfg(_M):
    init_settle_s: float = 1.0
    suspect_timeout_s: float = 3.0
    coincidence_s: float = 1.0
    wrist: WristCfg = WristCfg()
    radar: RadarRuleCfg = RadarRuleCfg()
    lying_still: LyingStillCfg = LyingStillCfg()


class ServerCfg(_M):
    operator_host: str = "127.0.0.1"
    operator_port: int = 8765
    mobile_host: str = "0.0.0.0"
    mobile_port: int = 8000
    status_push_hz: float = 5.0


class ApnsCfg(_M):
    enabled: bool = False
    use_sandbox: bool = True


class Config(_M):
    data_dir: str = "data"
    sources: SourcesCfg = SourcesCfg()
    actuators: ActuatorsCfg = ActuatorsCfg()
    fusion: FusionCfg = FusionCfg()
    server: ServerCfg = ServerCfg()
    apns: ApnsCfg = ApnsCfg()

    def version_hash(self) -> str:
        """配置内容指纹，写入日志，便于回放时确认用的是哪份配置。"""
        blob = json.dumps(self.model_dump(mode="json"), sort_keys=True).encode()
        return hashlib.sha256(blob).hexdigest()[:12]


def _deep_merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config(config_dir: str | Path = "config", extra: Optional[dict] = None) -> Config:
    config_dir = Path(config_dir)
    data: dict = {}
    for name in ("default.yaml", "local.yaml"):
        p = config_dir / name
        if p.exists():
            data = _deep_merge(data, yaml.safe_load(p.read_text(encoding="utf-8")) or {})
    if extra:
        data = _deep_merge(data, extra)
    return Config.model_validate(data)
