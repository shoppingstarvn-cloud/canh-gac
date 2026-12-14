'use strict';
// Nạp biến môi trường của app từ /run/smai/env.json TRƯỚC khi app chạy
// (gắn bằng NODE_OPTIONS="--require /run/smai/env-preload.cjs").
// Biến đã đặt sẵn trong docker compose (PORT, DISABLE_CRONS…) được GIỮ NGUYÊN.
// Bí mật không đi qua "docker inspect" vì chỉ nằm trong tệp gắn vào, chỉ-đọc.
try {
  const fs = require('fs');
  const file = process.env.SMAI_ENV_FILE || '/run/smai/env.json';
  if (fs.existsSync(file)) {
    const data = JSON.parse(fs.readFileSync(file, 'utf8'));
    for (const [k, v] of Object.entries(data)) {
      if (process.env[k] === undefined && typeof v === 'string') process.env[k] = v;
    }
  }
} catch (e) {
  console.error('[env-preload] không đọc được tệp biến môi trường:', e.message);
}
