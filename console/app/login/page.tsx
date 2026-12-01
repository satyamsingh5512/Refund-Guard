import { loginAction } from "../actions";

export default async function LoginPage({ searchParams }: { searchParams: Promise<Record<string, string>> }) {
  const params = await searchParams;
  const demo = process.env.DEMO_MODE === "true";
  return (
    <div className="login">
      <h1>Sign in</h1>
      <p className="sub">Approvers review refunds the agent proposed and the policy rules sent to a human.</p>
      {params.error && <p className="notice notice-error" role="alert">Wrong username or password.</p>}
      {params.expired && <p className="notice">Your session ended. Sign in again.</p>}
      <form action={loginAction} className="panel">
        <div className="field">
          <label htmlFor="username">Username</label>
          <input id="username" name="username" autoComplete="username" required />
        </div>
        <div className="field">
          <label htmlFor="password">Password</label>
          <input id="password" name="password" type="password" autoComplete="current-password" required />
        </div>
        <button type="submit" className="primary">Sign in</button>
      </form>
      {demo && (
        <p className="hint">
          Demo mode: sign in with the demo approver account from the README. All data here is synthetic.
        </p>
      )}
    </div>
  );
}
