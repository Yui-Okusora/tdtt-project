/** Same-origin authentication API. Never verify credentials from hard-coded frontend values. */
const BASE = "./api/auth";

/** @param {string} path - API action; @param {object} [body] - JSON payload */
async function request(path, { method = "POST", body } = {}) {
  if (!["GET", "POST"].includes(method)) throw new Error("Unsupported auth method");
  if (method === "GET" && body !== undefined) throw new Error("GET cannot contain login data");
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 12000);
  try {
    const response = await fetch(`${BASE}/${path}`, {
      method,
      credentials: "same-origin",
      headers: method === "GET" ? {} : { "Content-Type": "application/json" },
      body: method === "GET" ? undefined : JSON.stringify(body ?? {}),
      signal: controller.signal,
    });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) {
      const error = new Error(
        payload.message || "Không thể xử lý yêu cầu lúc này. Vui lòng thử lại sau.",
      );
      error.status = response.status;
      error.code = payload.code;
      error.email = payload.email;
      throw error;
    }
    return payload;
  } catch (error) {
    if (error.name === "AbortError")
      throw new Error("Yêu cầu hết thời gian xử lý.");
    if (error instanceof TypeError)
      throw new Error(
        "Không thể kết nối tới hệ thống. Vui lòng kiểm tra mạng và thử lại.",
      );
    throw error;
  } finally {
    clearTimeout(timer);
  }
}

export const registerAccount = ({ username, email, password }) =>
  request("register", { body: { username, email, password } });
export const loginAccount = ({ username, password }) =>
  request("login", { body: { username, password } });
export const currentAccount = () => request("me", { method: "GET" });
export const logoutAccount = () => request("logout", { method: "POST", body: {} });
export const verifyEmail = ({ email, code }) =>
  request("verify-email", { body: { email, code } });
export const resendVerification = ({ email }) =>
  request("resend-verification", { body: { email } });
export const forgotPassword = ({ email }) =>
  request("forgot-password", { body: { email } });
export const resetPassword = ({ email, code, newPassword }) =>
  request("reset-password", { body: { email, code, newPassword } });
