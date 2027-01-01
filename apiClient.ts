import http from "node:http";
import * as https from "node:https";
import tls from "node:tls";
import crypto from "node:crypto";
import { chromium } from "playwright";

const LLM_URL = "https://commentllm.com/api";
const MAIL_URL = "https://www.tempmail.ai/api/v1";

const PROXY_SOURCES = [
  "https://api.proxyscrape.com/v2/?request=displayproxies&protocol=http&timeout=5000&country=all&ssl=yes&anonymity=all",
  "https://raw.githubusercontent.com/TheSpeedX/PROXY-List/master/http.txt",
];

function sleep(ms: number) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function getFreeProxy(
  testUrl = "https://wtfismyip.com/json",
  batchSize = 10,
  skip = new Set<string>()
) {
  for (const src of PROXY_SOURCES) {
    try {
      const text = await (await fetch(src)).text();
      const proxies = text.split(/\r?\n/).map((s) => s.trim()).filter((p) => p && !skip.has(p));
      for (let i = 0; i < proxies.length; i += batchSize) {
        try {
          return await Promise.any(
            proxies.slice(i, i + batchSize).map((p) =>
              fetchViaProxy(testUrl, {}, p, 3000).then(() => p)
            )
          );
        } catch (err) {
          console.warn(`Proxy batch ${i / batchSize + 1} failed:`, err);
        }
      }
    } catch (err) {
      console.warn(`Proxy source ${src} failed:`, err);
    }
  }
  throw new Error("Không tìm thấy proxy sống");
}

function fetchViaProxy(
  url: string,
  { method = "GET", headers = {}, body }: { method?: string; headers?: Record<string, string>; body?: string },
  proxy: string,
  timeoutMs = 6000
) {
  return new Promise((resolve, reject) => {
    const u = new URL(url);
    const [proxyHost, proxyPort] = proxy.split(":");
    const targetPort = Number(u.port) || 443;
    let activeSocket: tls.TLSSocket | undefined;

    const req = http.request({
      host: proxyHost,
      port: Number(proxyPort),
      method: "CONNECT",
      path: `${u.hostname}:${targetPort}`,
    });

    const timer = setTimeout(() => {
      activeSocket?.destroy();
      req.destroy(new Error("Proxy timeout"));
    }, timeoutMs);

    req.on("connect", (res, socket) => {
      if (res.statusCode !== 200) {
        clearTimeout(timer);
        socket.destroy();
        return reject(new Error(`Proxy CONNECT ${res.statusCode}`));
      }

      activeSocket = tls.connect({ socket, servername: u.hostname });
      const httpsReq = https.request(
        {
          hostname: u.hostname,
          port: targetPort,
          path: u.pathname + u.search,
          method,
          headers,
          createConnection: () => activeSocket as tls.TLSSocket,
        },
        (httpsRes) => {
          const chunks: Buffer[] = [];
          httpsRes.on("data", (c) => chunks.push(c));
          httpsRes.on("end", () => {
            clearTimeout(timer);
            const text = Buffer.concat(chunks).toString("utf8");
            let data: unknown = null;
            try {
              data = JSON.parse(text);
            } catch {
              // ignore JSON parse errors, data stays null
            }
            const status = httpsRes.statusCode ?? 0;
            if (status < 200 || status >= 300) {
              return reject(new Error(`HTTP ${status}: ${JSON.stringify(data)}`));
            }
            resolve(data);
          });
        }
      );

      httpsReq.on("error", (err) => {
        clearTimeout(timer);
        reject(err);
      });
      if (body !== undefined) httpsReq.write(body);
      httpsReq.end();
    });

    req.on("error", (err) => {
      clearTimeout(timer);
      reject(err);
    });
    req.end();
  });
}

function getBrowserHeaders(url: string): Record<string, string> {
  const origin = new URL(url).origin;
  return {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "vi-VN,vi;q=0.9,en-US;q=0.8,en;q=0.7",
    "Origin": origin,
    "Referer": `${origin}/`,
    "sec-ch-ua": '"Google Chrome";v="131", "Chromium";v="131", "Not_A Brand";v="24"',
    "sec-ch-ua-mobile": "?0",
    "sec-ch-ua-platform": '"Windows"',
    "Sec-Fetch-Dest": "empty",
    "Sec-Fetch-Mode": "cors",
    "Sec-Fetch-Site": "same-origin",
  };
}

async function request(
  url: string,
  method = "GET",
  body?: unknown,
  headers: Record<string, string> = {},
  proxy?: string
) {
  const finalHeaders = {
    ...getBrowserHeaders(url),
    "Content-Type": "application/json",
    ...headers,
  };
  const payload = body !== undefined ? JSON.stringify(body) : undefined;

  if (proxy) return fetchViaProxy(url, { method, headers: finalHeaders, body: payload }, proxy);

  const res = await fetch(url, { method, headers: finalHeaders, body: payload });
  const data = await res.json().catch(() => null);
  if (!res.ok) throw new Error(`HTTP ${res.status}: ${JSON.stringify(data)}`);
  return data;
}

function randomStr(chars: string, length: number): string {
  return Array.from({ length }, () => chars[Math.floor(Math.random() * chars.length)]).join("");
}

function randomPassword(length = 12): string {
  const upper = "ABCDEFGHIJKLMNOPQRSTUVWXYZ";
  const special = "!@#$%^&*";
  const all = "abcdefghijklmnopqrstuvwxyz0123456789" + upper + special;
  const chars = [
    randomStr(upper, 1),
    randomStr(special, 1),
    ...randomStr(all, Math.max(0, length - 2)),
  ];
  return chars.sort(() => Math.random() - 0.5).join("");
}

async function readMail(token: string, proxy?: string) {
  try {
    const data = await request(
      `${MAIL_URL}/messages?limit=100`,
      "GET",
      undefined,
      { Authorization: `Bearer ${token}` },
      proxy
    );
    return Array.isArray(data?.items) ? data.items : [];
  } catch (err) {
    console.error("Đọc mail thất bại:", err);
    throw err;
  }
}

async function getLatestMessage(token: string, proxy?: string) {
  const messages = await readMail(token, proxy);
  return messages[0];
}

async function createMailAccount(proxy?: string) {
  const { address, password: mailPassword } = await request(
    `${MAIL_URL}/accounts`,
    "POST",
    {},
    {},
    proxy
  );
  const { token, id } = await request(
    `${MAIL_URL}/token`,
    "POST",
    { address, password: mailPassword },
    {},
    proxy
  );
  return {
    mailAddress: address as string,
    password: randomPassword(),
    token: token as string,
    id: id as string,
  };
}

async function deleteMailAccount(token: string, id: string, proxy?: string) {
  try {
    await request(
      `${MAIL_URL}/accounts/${id}`,
      "DELETE",
      undefined,
      { Authorization: `Bearer ${token}` },
      proxy
    );
  } catch (err) {
    console.error("Xóa tài khoản mail thất bại:", err);
    throw err;
  }
}

// async function createAccount(
//   mailAddress: string,
//   proxy?: string,
//   captcha?: string
// ) {
//   try {
//     const extraHeaders: Record<string, string> = {};
//     if (captcha) {
//       extraHeaders["x-captcha-response"] = captcha;
//     }
//     return await request(
//       `${LLM_URL}/auth/sign-up/email`,
//       "POST",
//       {
//         callbackUrl: "console/settings/account",
//         email: mailAddress,
//         name: mailAddress.split("@")[0],
//         password: crypto.randomUUID() + crypto.randomUUID(),
//       },
//       extraHeaders,
//       proxy
//     );
//   } catch (err) {
//     console.error("Tạo tài khoản thất bại:", err);
//     throw err;
//   }
// }

async function getCaptcha(mailAddress: string) {
  // const browser = await chromium.launch({ headless: false, channel: "msedge" });
  const context = await chromium.launchPersistentContext("./pw-profile-chrome", {
  headless: false,
  channel: "chrome",
  viewport: null,
});
  const page = context.pages()[0] ?? await context.newPage();

  await page.goto(LLM_URL.split("/").map((item, i, arr) => (i === arr.length - 1 ? "get-access" : item)).join("/"));

  await page.fill('input[autocomplete="name"]', mailAddress.split("@")[0]);
  await page.fill('input[autocomplete="email"]', mailAddress);

  console.log(await page.evaluate(() => ({
    ua: navigator.userAgent,
    webdriver: navigator.webdriver,
    language: navigator.language,
    timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
  })));
  // await page.fill('input[type="checkbox"]', true);
  
  const [response] = await Promise.all([
    page.waitForResponse((response) => response.url().includes("auth/sign-up/email") && response.status() === 200),
    page.click('button[type="submit"]'),
  ]);

  console.log("Response from sign-up:", await response.json());

  sleep(5000); // Wait for 5 seconds to allow any potential redirects or additional processing
  await page.close();
}

async function main() {
  const usedProxies = new Set<string>();
  let proxy = await getFreeProxy(`${MAIL_URL}/domains`, 10, usedProxies);
  let mail!: Awaited<ReturnType<typeof createMailAccount>>;

  for (let i = 0; i < 5; i++) {
    try {
      console.log("Đang dùng proxy:", proxy);
      mail = await createMailAccount(proxy);
      break;
    } catch (err) {
      if (!String(err).includes("active_account_limit_reached") || i === 4) throw err;
      console.warn("Proxy hết lượt tạo mail (409), đang đổi proxy...");
      usedProxies.add(proxy);
      proxy = await getFreeProxy(`${MAIL_URL}/domains`, 10, usedProxies);
    }
  }

  const { mailAddress, password, token, id } = mail;
  // console.log("Tài khoản mail đã được tạo:", mailAddress, password, token, id);

  // console.log(await readMail(token, proxy));
  await getCaptcha(mailAddress);
  // const accountCreationResponse = await createAccount(mailAddress, proxy);
  // console.log("Tài khoản đã được tạo:", accountCreationResponse);
  await deleteMailAccount(token, id, proxy);
}

main().catch(console.error);
