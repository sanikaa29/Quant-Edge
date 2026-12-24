import crypto from "crypto";

/**
 * Passwords: scrypt with a random per-user salt, stored as "scrypt$<salt>$<hash>".
 * Hashes from the old scheme (single SHA-256 with a fixed salt) still verify and are
 * upgraded to scrypt on the user's next successful login (see needsRehash).
 *
 * Tokens: signed with HMAC-SHA256 using SESSION_SECRET, which must be set.
 */

const SECRET = process.env.SESSION_SECRET;
if (!SECRET || SECRET.length < 32) {
  throw new Error("SESSION_SECRET must be set to a random string of at least 32 characters.");
}

const KEY_LEN = 64;

function safeEqual(a: string, b: string): boolean {
  const x = Buffer.from(a);
  const y = Buffer.from(b);
  return x.length === y.length && crypto.timingSafeEqual(x, y);
}

export function hashPassword(password: string): string {
  const salt = crypto.randomBytes(16).toString("hex");
  const hash = crypto.scryptSync(password, salt, KEY_LEN).toString("hex");
  return `scrypt$${salt}$${hash}`;
}

function legacyHash(password: string): string {
  return crypto.createHash("sha256").update(password + "quantedge_salt").digest("hex");
}

export function verifyPassword(password: string, stored: string): boolean {
  if (stored.startsWith("scrypt$")) {
    const [, salt, hash] = stored.split("$");
    if (!salt || !hash) return false;
    const candidate = crypto.scryptSync(password, salt, KEY_LEN).toString("hex");
    return safeEqual(candidate, hash);
  }
  return safeEqual(legacyHash(password), stored);
}

export function needsRehash(stored: string): boolean {
  return !stored.startsWith("scrypt$");
}

function sign(payload: string): string {
  return crypto.createHmac("sha256", SECRET as string).update(payload).digest("hex");
}

export function generateToken(userId: number, email: string): string {
  const payload = JSON.stringify({ userId, email, exp: Date.now() + 7 * 24 * 60 * 60 * 1000 });
  return Buffer.from(payload).toString("base64") + "." + sign(payload);
}

export function verifyToken(token: string): { userId: number; email: string } | null {
  try {
    const [payloadB64, sig] = token.split(".");
    if (!payloadB64 || !sig) return null;
    const payload = Buffer.from(payloadB64, "base64").toString();
    if (!safeEqual(sig, sign(payload))) return null;
    const data = JSON.parse(payload);
    if (typeof data.exp !== "number" || Date.now() > data.exp) return null;
    return { userId: data.userId, email: data.email };
  } catch {
    return null;
  }
}
