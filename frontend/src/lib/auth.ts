
import GoogleProvider from "next-auth/providers/google"
import CredentialsProvider from "next-auth/providers/credentials"
import { NextAuthOptions } from "next-auth"
import { timingSafeEqual } from "node:crypto"
import { isAdminEmail } from "./adminEmails"

const password = process.env.LOCAL_ADMIN_PASSWORD
const origin = process.env.LOCAL_ADMIN_ORIGIN
const adminEmail = process.env.ADMIN_EMAILS?.split(",")
  .map((email) => email.trim().toLowerCase())
  .find((email) => /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email) && isAdminEmail(email, process.env.ADMIN_EMAILS))

let localHost: string | undefined
try {
  if (origin && /^http:\/\/127\.0\.0\.1:[0-9]+$/.test(origin)) {
    const url = new URL(origin)
    if (url.port) localHost = url.host
  }
} catch {
  // Invalid origins disable the local provider.
}

export const authOptions: NextAuthOptions = {
  providers: [
    GoogleProvider({
      clientId: process.env.GOOGLE_CLIENT_ID || process.env.NEXT_PUBLIC_GOOGLE_CLIENT_ID || "",
      clientSecret: process.env.GOOGLE_CLIENT_SECRET || "",
    }),
    ...(process.env.NODE_ENV === "development" && password && password.trim().length >= 16 && localHost && adminEmail
      ? [CredentialsProvider({
          id: "local-admin",
          name: "Local Admin",
          credentials: { password: { label: "Password", type: "password" } },
          async authorize(credentials, request) {
            const headers = request.headers
            if (headers?.host !== localHost ||
                (headers?.["x-forwarded-host"] !== undefined && headers["x-forwarded-host"] !== localHost) ||
                typeof credentials?.password !== "string") return null
            const supplied = Buffer.from(credentials.password)
            const expected = Buffer.from(password)
            if (supplied.length !== expected.length || !timingSafeEqual(supplied, expected)) return null
            return { id: adminEmail, email: adminEmail, name: "Local Admin" }
          },
        })]
      : []),
  ],
  callbacks: {
    async jwt({ token, account }) {
      if (account) token.appProvider = account.provider;
      return token;
    },
    async session({ session, token }) {
      // 세선에 사용자 ID 등 추가 정보 포함 가능
      return session
    },
  },
  logger: {
    error(code, metadata) {
      console.error(code, metadata)
    },
    warn(code) {
      // ignore warnings
    },
    debug(code, metadata) {
      // ignore debug messages
    },
  },
  secret: process.env.NEXTAUTH_SECRET,
  // pages: {
  //   signIn: '/auth/signin', // 커스텀 로그인 페이지 (옵션)
  // }
}
