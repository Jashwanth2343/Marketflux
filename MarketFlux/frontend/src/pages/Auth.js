import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { Eye, EyeOff, AlertCircle, Loader2 } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Tabs, TabsList, TabsTrigger, TabsContent } from '@/components/ui/tabs';
import { useAuth } from '@/contexts/AuthContext';
import BrandMark from '@/components/BrandMark';

export default function Auth() {
  const navigate = useNavigate();
  const { login, register, loginWithGoogle } = useAuth();
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');

  const [loginEmail, setLoginEmail] = useState('');
  const [loginPassword, setLoginPassword] = useState('');
  const [showLoginPw, setShowLoginPw] = useState(false);

  const [regName, setRegName] = useState('');
  const [regEmail, setRegEmail] = useState('');
  const [regPassword, setRegPassword] = useState('');
  const [showRegPw, setShowRegPw] = useState(false);

  const handleLogin = async (e) => {
    e.preventDefault();
    setError('');
    setLoading(true);
    try {
      await login(loginEmail, loginPassword);
      navigate('/copilot');
    } catch (err) {
      setError(err.message || 'Sign in failed.');
    } finally {
      setLoading(false);
    }
  };

  const handleRegister = async (e) => {
    e.preventDefault();
    setError('');
    setLoading(true);
    try {
      await register(regEmail, regPassword, regName);
      navigate('/copilot');
    } catch (err) {
      setError(err.message || 'Account creation failed.');
    } finally {
      setLoading(false);
    }
  };

  return (
    <div
      className="min-h-full flex items-center justify-center p-6 bg-background"
      style={{
        backgroundImage: 'radial-gradient(ellipse 60% 45% at 50% 0%, rgba(100,116,139,0.12), transparent 70%)',
      }}
      data-testid="auth-page"
    >
      <div className="w-full max-w-sm rounded-2xl border border-border bg-card p-6 sm:p-7">
        <div className="mb-6 flex flex-col items-center text-center">
          <div className="mb-3 inline-flex h-10 w-10 items-center justify-center rounded-xl border border-border bg-background text-foreground">
            <BrandMark className="h-5 w-5" />
          </div>
          <h1 className="text-lg font-semibold tracking-tight text-foreground">MarketFlux</h1>
          <p className="mt-1 text-xs text-muted-foreground">
            Research, conviction tracking, and paper trading.
          </p>
        </div>

        <Button
          data-testid="google-login-btn"
          type="button"
          variant="outline"
          onClick={loginWithGoogle}
          className="w-full h-10 rounded-lg border-border bg-background text-xs font-medium text-foreground hover:bg-muted mb-5"
        >
          <svg className="w-4 h-4 mr-2" viewBox="0 0 24 24">
            <path fill="#4285F4" d="M22.56 12.25c0-.78-.07-1.53-.2-2.25H12v4.26h5.92a5.06 5.06 0 0 1-2.2 3.32v2.77h3.57c2.08-1.92 3.28-4.74 3.28-8.1z" />
            <path fill="#34A853" d="M12 23c2.97 0 5.46-.98 7.28-2.66l-3.57-2.77c-.98.66-2.23 1.06-3.71 1.06-2.86 0-5.29-1.93-6.16-4.53H2.18v2.84C3.99 20.53 7.7 23 12 23z" />
            <path fill="#FBBC05" d="M5.84 14.09c-.22-.66-.35-1.36-.35-2.09s.13-1.43.35-2.09V7.07H2.18C1.43 8.55 1 10.22 1 12s.43 3.45 1.18 4.93l2.85-2.22.81-.62z" />
            <path fill="#EA4335" d="M12 5.38c1.62 0 3.06.56 4.21 1.64l3.15-3.15C17.45 2.09 14.97 1 12 1 7.7 1 3.99 3.47 2.18 7.07l3.66 2.84c.87-2.6 3.3-4.53 6.16-4.53z" />
          </svg>
          Continue with Google
        </Button>

        <div className="relative mb-5">
          <div className="absolute inset-0 flex items-center">
            <span className="w-full border-t border-border" />
          </div>
          <div className="relative flex justify-center text-[11px] uppercase tracking-wider">
            <span className="bg-card px-2 text-muted-foreground">or</span>
          </div>
        </div>

        {error && (
          <div className="mb-4 flex items-start gap-2 rounded-lg border border-[#EF5350]/30 bg-[#EF5350]/10 px-3 py-2 text-xs text-[#EF5350]">
            <AlertCircle className="h-3.5 w-3.5 mt-0.5 flex-shrink-0" />
            <span>{error}</span>
          </div>
        )}

        <Tabs defaultValue="login">
          <TabsList className="grid w-full grid-cols-2 mb-4 h-9 bg-muted p-0.5 rounded-lg">
            <TabsTrigger value="login" className="text-xs rounded-md data-[state=active]:bg-background data-[state=active]:text-foreground">
              Sign in
            </TabsTrigger>
            <TabsTrigger value="register" className="text-xs rounded-md data-[state=active]:bg-background data-[state=active]:text-foreground">
              Create account
            </TabsTrigger>
          </TabsList>

          <TabsContent value="login" className="mt-0">
            <form onSubmit={handleLogin} className="space-y-3.5">
              <div>
                <Label htmlFor="login-email" className="text-xs text-muted-foreground">Email</Label>
                <Input
                  id="login-email"
                  type="email"
                  required
                  value={loginEmail}
                  onChange={(e) => setLoginEmail(e.target.value)}
                  placeholder="you@domain.com"
                  className="mt-1 h-9 bg-background border-border"
                />
              </div>
              <div>
                <Label htmlFor="login-password" className="text-xs text-muted-foreground">Password</Label>
                <div className="relative mt-1">
                  <Input
                    id="login-password"
                    type={showLoginPw ? 'text' : 'password'}
                    required
                    value={loginPassword}
                    onChange={(e) => setLoginPassword(e.target.value)}
                    placeholder="••••••••"
                    className="h-9 bg-background border-border pr-9"
                  />
                  <button
                    type="button"
                    onClick={() => setShowLoginPw((v) => !v)}
                    className="absolute right-2.5 top-1/2 -translate-y-1/2 text-muted-foreground hover:text-foreground"
                  >
                    {showLoginPw ? <EyeOff className="h-3.5 w-3.5" /> : <Eye className="h-3.5 w-3.5" />}
                  </button>
                </div>
              </div>
              <Button type="submit" disabled={loading} className="w-full h-9 rounded-full text-xs font-medium mt-1">
                {loading && <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" />}
                Sign in
              </Button>
            </form>
          </TabsContent>

          <TabsContent value="register" className="mt-0">
            <form onSubmit={handleRegister} className="space-y-3.5">
              <div>
                <Label htmlFor="reg-name" className="text-xs text-muted-foreground">Name</Label>
                <Input
                  id="reg-name"
                  required
                  value={regName}
                  onChange={(e) => setRegName(e.target.value)}
                  placeholder="Your name"
                  className="mt-1 h-9 bg-background border-border"
                />
              </div>
              <div>
                <Label htmlFor="reg-email" className="text-xs text-muted-foreground">Email</Label>
                <Input
                  id="reg-email"
                  type="email"
                  required
                  value={regEmail}
                  onChange={(e) => setRegEmail(e.target.value)}
                  placeholder="you@domain.com"
                  className="mt-1 h-9 bg-background border-border"
                />
              </div>
              <div>
                <Label htmlFor="reg-password" className="text-xs text-muted-foreground">Password</Label>
                <div className="relative mt-1">
                  <Input
                    id="reg-password"
                    type={showRegPw ? 'text' : 'password'}
                    required
                    minLength={8}
                    value={regPassword}
                    onChange={(e) => setRegPassword(e.target.value)}
                    placeholder="8+ characters"
                    className="h-9 bg-background border-border pr-9"
                  />
                  <button
                    type="button"
                    onClick={() => setShowRegPw((v) => !v)}
                    className="absolute right-2.5 top-1/2 -translate-y-1/2 text-muted-foreground hover:text-foreground"
                  >
                    {showRegPw ? <EyeOff className="h-3.5 w-3.5" /> : <Eye className="h-3.5 w-3.5" />}
                  </button>
                </div>
              </div>
              <Button type="submit" disabled={loading} className="w-full h-9 rounded-full text-xs font-medium mt-1">
                {loading && <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" />}
                Create account
              </Button>
            </form>
          </TabsContent>
        </Tabs>
      </div>
    </div>
  );
}
