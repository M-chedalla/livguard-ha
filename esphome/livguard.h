// LivGuard lithium battery (LivMonitor 360) BLE protocol helpers.
// Decoded from a Bluetooth capture and the app's own parser (com.smartinverter).
//
// GATT
//   service  18424398-7cbc-11e9-8f9e-2a86e4085a59
//   write    2d86686a-53dc-25b3-0c4a-f0e10c8dee20
//   notify   15005991-b131-3396-014c-664c9867b917
//
// Login: after notifications are enabled the battery sends "LM$" + N digit
// bytes + "#". The reply is "LM$" + 6 ASCII digits + "#" (see auth_reply).
//
// Frames: 0x23 cmd page 0x00 len data[len] checksum 0x7E
//   checksum = -(sum of bytes from cmd up to the last data byte) & 0xFF
//   cmd 0x01 = request, 0x02 = reply. Page 0x00 = live status,
//   0x06 = serials/counters, 0x0B = charge/backup time.
#pragma once

#include <cstdint>
#include <cstdlib>
#include <string>
#include <vector>

namespace lgbms {

inline bool is_challenge(const std::vector<uint8_t> &x) {
  return x.size() >= 9 && x[0] == 'L' && x[1] == 'M' && x[2] == '$' && x.back() == '#';
}

// Same maths as the app's UtilKt.getAuthKey (Java 32-bit int arithmetic).
inline std::vector<uint8_t> auth_reply(const std::vector<uint8_t> &x) {
  std::string digits;
  for (size_t i = 3; i + 1 < x.size(); i++) digits += std::to_string(x[i]);
  int32_t n = (int32_t) std::strtol(digits.c_str(), nullptr, 10);
  int32_t d2 = digits[2] - '0', d3 = digits[3] - '0', d4 = digits[4] - '0';
  int32_t v = (int32_t) ((uint32_t) d2 ^ (uint32_t) (d3 * (d4 + (n >> 2))));
  std::string s = std::to_string(v);
  if (s.size() > 6) s = s.substr(s.size() - 6);
  while (s.size() < 6) s = "0" + s;
  std::string msg = "LM$" + s + "#";
  return std::vector<uint8_t>(msg.begin(), msg.end());
}

inline std::vector<uint8_t> poll(uint8_t page) {
  std::vector<uint8_t> f = {0x23, 0x01, page, 0x00, 0x06, 0, 0, 0, 0, 0, 0, 0, 0x7E};
  f[11] = (uint8_t) (-(0x01 + page + 0x06));
  return f;
}

// Joins notification chunks into whole frames (replies can be split by MTU).
class Assembler {
 public:
  // Returns true and fills `frame` when a complete, checksum-valid frame is ready.
  bool feed(const std::vector<uint8_t> &chunk, std::vector<uint8_t> &frame) {
    if (!chunk.empty() && chunk[0] == 0x23) buf_.clear();
    if (buf_.empty() && (chunk.empty() || chunk[0] != 0x23)) return false;
    buf_.insert(buf_.end(), chunk.begin(), chunk.end());
    if (buf_.size() < 5) return false;
    size_t need = (size_t) buf_[4] + 7;
    if (buf_.size() < need) return false;
    bool ok = buf_[need - 1] == 0x7E;
    uint8_t sum = 0;
    for (size_t i = 1; i < need - 2; i++) sum += buf_[i];
    ok = ok && (uint8_t) (-sum) == buf_[need - 2];
    if (ok) frame.assign(buf_.begin(), buf_.begin() + need);
    buf_.clear();
    return ok;
  }
  void reset() { buf_.clear(); }

 private:
  std::vector<uint8_t> buf_;
};

struct Status {
  float cell[8];            // V
  float cell_max, cell_min, cell_avg;  // V
  uint8_t cell_max_id, cell_min_id;
  float current;            // A, negative = discharging
  float voltage;            // V
  uint16_t cycles;
  int8_t temp_max, temp_min;  // °C
  uint16_t cell_delta_mv;
  uint8_t soc_raw;          // % as reported by the BMS
  uint8_t soc_display;      // % as the app shows it
  float remaining_ah;
  uint8_t soh;              // %
  int8_t fet_temp;          // °C
  uint8_t state;            // 1 idle, 2 charging, 3 full, 4 discharging ...
  float lifetime_charged_ah, lifetime_discharged_ah;
};

inline uint16_t u16(const uint8_t *p) { return (uint16_t) ((p[0] << 8) | p[1]); }
inline uint32_t u32(const uint8_t *p) {
  return ((uint32_t) p[0] << 24) | ((uint32_t) p[1] << 16) | ((uint32_t) p[2] << 8) | p[3];
}

inline bool parse_status(const std::vector<uint8_t> &f, Status &s) {
  if (f.size() < 5 || f[1] != 0x02 || f[2] != 0x00 || f[4] < 93) return false;
  const uint8_t *d = f.data() + 5;
  for (int i = 0; i < 8; i++) s.cell[i] = u16(d + 2 * i) / 10000.0f;
  s.cell_max = u16(d + 32) / 1000.0f;
  s.cell_min = u16(d + 34) / 1000.0f;
  s.cell_avg = u16(d + 36) / 1000.0f;
  s.cell_max_id = d[38];
  s.cell_min_id = d[39];
  s.current = (int32_t) u32(d + 40) / 1000.0f;
  s.voltage = u16(d + 44) / 1000.0f;
  s.cycles = u16(d + 46);
  s.temp_max = (int8_t) d[48];
  s.temp_min = (int8_t) d[49];
  s.cell_delta_mv = u16(d + 52);
  s.soc_raw = d[54];
  s.soc_display = s.soc_raw > 5 ? (uint8_t) ((((s.soc_raw - 5) * 1000) / 95 + 2) / 10) : 0;
  s.remaining_ah = u32(d + 55) / 1000.0f;
  s.soh = d[59];
  s.fet_temp = (int8_t) d[60];
  s.state = d[61];
  s.lifetime_charged_ah = u32(d + 85) / 1000.0f;
  s.lifetime_discharged_ah = u32(d + 89) / 1000.0f;
  return true;
}

// Page 0x0B: minutes until full, and backup minutes left.
inline bool parse_times(const std::vector<uint8_t> &f, uint16_t &charge_min, uint16_t &backup_min) {
  if (f.size() < 9 || f[1] != 0x02 || f[2] != 0x0B || f[4] < 4) return false;
  charge_min = u16(f.data() + 5);
  backup_min = u16(f.data() + 7);
  return true;
}

inline const char *state_name(uint8_t st) {
  switch (st) {
    case 0x01: return "Idle";
    case 0x02: return "Charging";
    case 0x03: return "Fully charged";
    case 0x04: return "Discharging";
    case 0x05: return "Reserve";
    case 0x06: return "Fully discharged";
    case 0x07: return "Sleep";
    case 0x08: return "Immobilised";
    case 0x09: return "Regen";
    case 0x20: return "Battery fault";
    case 0x40: return "Hardware fault";
    default: return "Unknown";
  }
}

}  // namespace lgbms
