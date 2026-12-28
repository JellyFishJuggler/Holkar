import { StrictMode, useEffect, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { GoogleOAuthProvider } from '@react-oauth/google';
import App from './App.jsx';
import { getConfig } from './api.js';
import { initAnalytics } from './utils/analytics.js';
import './styles.css';

initAnalytics();

// Render immediately with the build-time client ID (if any), then upgrade to
// the runtime client ID served by GET /config once it arrives. Blocking the
// first paint on /config previously left the whole app (and the Google
// button) blank whenever that request was slow or failed.
function Root() {
  const [clientId, setClientId] = useState(
    import.meta.env.VITE_GOOGLE_CLIENT_ID || '',
  );

  useEffect(() => {
    let cancelled = false;
    getConfig()
      .then(({ data }) => {
        if (!cancelled && data.google_client_id) {
          setClientId(data.google_client_id);
        }
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, []);

  return (
    <GoogleOAuthProvider clientId={clientId}>
      <App />
    </GoogleOAuthProvider>
  );
}

createRoot(document.getElementById('root')).render(
  <StrictMode>
    <Root />
  </StrictMode>,
);
