// SPDX-License-Identifier: MIT

import { loadDotEnv } from "../src/config.js";

loadDotEnv();
const response = await fetch(`http://localhost:${process.env.PORT || 8788}/leads`, {
  method: "POST",
  headers: { "content-type": "application/json" },
  body: JSON.stringify({ name: "Asha Example", phone: process.argv[2] ?? "+15551234567", interest: "A product demo", consent: true }),
});
console.log(response.status, await response.text());
