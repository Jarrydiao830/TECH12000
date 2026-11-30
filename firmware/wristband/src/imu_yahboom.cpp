// 亚博六轴 IMU 串口驱动（协议解析见 yb_imu_protocol.h）。
//   - 模块串口 115200 bps，默认 25 Hz 输出；上电后约 5 s 才就绪（模块介绍：启动时间 5000 ms）。
//   - 设置频率命令没有应答：每秒统计一次实际收到的原始帧数，低于设定值的 80% 就重发
//     （同时请求一次版本号，模块有回复即说明 XIAO TX -> IMU RX 这条线通）。模块晚上电或中途复位也能补上。
//   - 帧内无时间戳：has_imu_time = false，时间以 XIAO 收齐该帧的时刻为准。
//   - 只用加速度和角速度（六轴）；磁力计、四元数、欧拉角帧解析后丢弃。
#ifndef IMU_SIM
#include <Arduino.h>
#include "esp_timer.h"
#include "board_config.h"
#include "imu_driver.h"
#include "yb_imu_protocol.h"

#if !defined(IMU_RX_PIN) || !defined(IMU_TX_PIN) || !defined(IMU_BAUD) || !defined(IMU_RATE_HZ)
#error "请在 board_config.h 中填写 IMU_RX_PIN / IMU_TX_PIN / IMU_BAUD / IMU_RATE_HZ"
#endif

static HardwareSerial &ImuSerial = Serial1;
static ybimu::Parser g_parser;
static uint32_t g_last_check_ms = 0, g_raw_at_check = 0, g_measured_hz = 0, g_rate_cmds = 0;
static uint32_t g_raw_frames = 0;

static void send_set_rate() {
  uint8_t cmd[8];
  size_t n = ybimu::build_set_rate(IMU_RATE_HZ, cmd);
  if (n) ImuSerial.write(cmd, n);
}

bool imu_begin() {
  ImuSerial.begin(IMU_BAUD, SERIAL_8N1, IMU_RX_PIN, IMU_TX_PIN);
  g_last_check_ms = millis();
  return true;
}

bool imu_poll(ImuReading &out) {
  uint32_t now_ms = millis();
  if (now_ms - g_last_check_ms >= 1000) {
    g_measured_hz = (g_raw_frames - g_raw_at_check) * 1000 / (now_ms - g_last_check_ms);
    g_raw_at_check = g_raw_frames;
    g_last_check_ms = now_ms;
    if (g_measured_hz < IMU_RATE_HZ * 8 / 10) {
      send_set_rate();
      uint8_t req[8];
      ImuSerial.write(req, ybimu::build_version_request(req));
      g_rate_cmds++;
    }
  }
  ybimu::Raw raw;
  while (ImuSerial.available() > 0) {
    if (g_parser.push((uint8_t)ImuSerial.read(), raw)) {
      g_raw_frames++;
      for (int i = 0; i < 3; i++) {
        out.accel[i] = raw.accel_ms2[i];
        out.gyro[i] = raw.gyro_dps[i];
      }
      out.has_imu_time = false;
      out.imu_time_us = 0;
      out.t_rx_us = esp_timer_get_time();
      return true;   // 一次返回一帧；主循环会继续调用直到读空
    }
  }
  return false;
}

void imu_debug_print() {
  Serial.printf("imu hz=%lu rate_cmds=%lu frames=%lu csum_err=%lu other=%lu resync=%lu ver_replies=%lu fw=V%u.%u.%u\n",
                (unsigned long)g_measured_hz, (unsigned long)g_rate_cmds, (unsigned long)g_parser.frames, (unsigned long)g_parser.checksum_errors,
                (unsigned long)g_parser.other_frames, (unsigned long)g_parser.resyncs,
                (unsigned long)g_parser.version_replies, g_parser.version[0], g_parser.version[1],
                g_parser.version[2]);
}
#endif
