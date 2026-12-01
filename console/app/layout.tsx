import type { Metadata } from "next";
import { cookies } from "next/headers";
import Link from "next/link";
import { logoutAction } from "./actions";
import { TOKEN_COOKIE } from "@/lib/api";
import "./globals.css";

export const metadata: Metadata = {
  title: "RefundGuard approvals",
  description: "Approval console for agent-proposed refunds",
};

export default async function RootLayout({ children }: { children: React.ReactNode }) {
  const signedIn = Boolean((await cookies()).get(TOKEN_COOKIE)?.value);
  return (
    <html lang="en">
      <body>
        <a className="skip" href="#main">Skip to content</a>
        <header className="topbar">
          <div className="wrap topbar-inner">
            <Link href="/" className="brand">RefundGuard</Link>
            {signedIn && (
              <nav aria-label="Main">
                <Link href="/">Approvals</Link>
                <Link href="/tickets">Tickets</Link>
                <Link href="/submit">Submit ticket</Link>
                <form action={logoutAction}>
                  <button type="submit" className="link-button">Sign out</button>
                </form>
              </nav>
            )}
          </div>
        </header>
        <main id="main" className="wrap">{children}</main>
      </body>
    </html>
  );
}
