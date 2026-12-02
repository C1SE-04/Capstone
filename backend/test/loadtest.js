import http from 'k6/http';
import { check, sleep } from 'k6';

export const options = {
  // Kịch bản: Bơm từ từ lên 20 user ảo, giữ nguyên 1 phút rồi giảm dần
  stages: [
    { duration: '30s', target: 20 },
    { duration: '1m', target: 20 },
    { duration: '30s', target: 0 },
  ],
};

export default function () {
  // URL chính xác của API trong backend/routers/chat.py
  const baseUrl = __ENV.BASE_URL || 'http://localhost:8000';
  const url = `${baseUrl}/chat/orchestrator`;

  // Dùng prefix guest- theo chuẩn session của /chat/orchestrator (tránh 404)
  // và gán IP riêng cho từng VU để mô phỏng 20 học sinh khác nhau
  const payload = JSON.stringify({
    session_id: 'guest-loadtest-vu-' + __VU,
    prompt: 'Giải thích cho tôi về định lý pytago',
  });

  const params = {
    headers: {
      'Content-Type': 'application/json',
      'X-Forwarded-For': '10.77.0.' + __VU,
    },
    timeout: '60s',
  };

  // Bắn request POST
  const res = http.post(url, payload, params);

  // Kiểm tra kết quả
  check(res, {
    'status is 200': (r) => r.status === 200,
    'no server error': (r) => r.status !== 500,
  });

  // Nghỉ 12s giữa mỗi lượt để 20 VUs không vượt ngưỡng rate-limit của 1 key test (<= 10 câu/VU)
  sleep(12);
}
