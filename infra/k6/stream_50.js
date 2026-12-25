import http from "k6/http";
import { check } from "k6";

// Reproducible k6 test: 50 concurrent streaming requests against Nginx /v1/chat/completions.
// Run: k6 run -e BASE_URL=http://localhost -e API_KEY=tm_live_... infra/k6/stream_50.js
export const options = {
  vus: 50,
  iterations: 50,
  thresholds: {
    http_req_failed: ["rate<0.01"],
  },
};

export default function () {
  const baseUrl = __ENV.BASE_URL || "http://localhost";
  const apiKey = __ENV.API_KEY || "";
  const payload = JSON.stringify({
    model: "auto",
    stream: true,
    messages: [{ role: "user", content: "Ping for concurrency check." }],
    max_completion_tokens: 32,
  });
  const res = http.post(`${baseUrl}/v1/chat/completions`, payload, {
    headers: {
      "Content-Type": "application/json",
      Authorization: `Bearer ${apiKey}`,
    },
    timeout: "60s",
  });
  check(res, {
    "status is 200": (r) => r.status === 200,
    "contains DONE": (r) => r.body && r.body.includes("data: [DONE]"),
  });
}
