// Layout and routing. Routes live in the URL hash (#/review, #/mail/<id>, …) so no router library is needed.

import { useCallback, useEffect, useState } from "react";
import { api } from "./api.js";
import { Sidebar } from "./components/Sidebar.jsx";
import { ToastProvider } from "./components/ToastProvider.jsx";
import { presetRange } from "./lib/format.js";
import { Dashboard } from "./pages/Dashboard.jsx";
import { AuditLog, Fallouts, ReviewQueue, SentEmails, ServiceNowChecks, SharePointTracker, Templates } from "./pages/Lists.jsx";
import { MailDetail } from "./pages/MailDetail.jsx";

function parseHash() {
  const path = window.location.hash.replace(/^#\/?/, "");
  const [page, ...rest] = path.split("/");
  if (page === "mail" && rest.length) return { page: "mail", id: decodeURIComponent(rest.join("/")) };
  return { page: page || "dashboard" };
}

const TITLES = {
  dashboard: "Dashboard",
  review: "Review queue",
  fallouts: "Fallouts",
  sent: "Sent emails",
  servicenow: "ServiceNow checks",
  sharepoint: "SharePoint tracker",
  templates: "Email templates",
  audit: "Audit log",
  mail: "Email",
};

export default function App() {
  const [route, setRoute] = useState(parseHash);
  // One date range for the whole dashboard; the default is the last 30 days.
  const [range, setRange] = useState(() => presetRange("30d"));
  const [counts, setCounts] = useState({});
  const [refreshKey, setRefreshKey] = useState(0);

  useEffect(() => {
    const onHash = () => {
      setRoute(parseHash());
      window.scrollTo(0, 0);
    };
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  const loadCounts = useCallback(() => {
    api
      .overview(presetRange("today"))
      .then((o) => setCounts({ pending: o.open_now.pending + o.open_now.failed, fallouts: o.open_now.fallouts }))
      .catch(() => setCounts({}));
  }, []);

  useEffect(loadCounts, [loadCounts, route]);

  useEffect(() => {
    document.title = `${TITLES[route.page] || "DIA"} · DIA Customer Emails`;
  }, [route.page]);

  const changed = useCallback(() => {
    loadCounts();
    setRefreshKey((k) => k + 1);
  }, [loadCounts]);

  const pages = {
    dashboard: <Dashboard range={range} setRange={setRange} onChanged={changed} />,
    review: <ReviewQueue refreshKey={refreshKey} />,
    fallouts: <Fallouts refreshKey={refreshKey} />,
    sent: <SentEmails range={range} setRange={setRange} />,
    servicenow: <ServiceNowChecks range={range} setRange={setRange} />,
    sharepoint: <SharePointTracker />,
    templates: <Templates />,
    audit: <AuditLog range={range} setRange={setRange} />,
    mail: route.id && <MailDetail key={route.id} messageId={route.id} onChanged={changed} />,
  };

  return (
    <ToastProvider>
      <div className="app-shell">
        <Sidebar active={route.page === "mail" ? null : route.page} counts={counts} />
        <main className="app-main">
          {pages[route.page] || (
            <div className="empty-state">
              <p className="empty-title">Page not found</p>
              <a className="btn" href="#/">Go to the dashboard</a>
            </div>
          )}
        </main>
      </div>
    </ToastProvider>
  );
}
