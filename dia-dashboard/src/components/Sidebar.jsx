// Grouped navigation, adapted from the other app's Sidebar.tsx (no login or user card here).

import { AlertIcon, DashboardIcon, DatabaseIcon, FileIcon, InboxIcon, ListIcon, SendIcon } from "./icons.jsx";

const GROUPS = [
  { label: "Overview", items: [{ route: "dashboard", label: "Dashboard", Icon: DashboardIcon }] },
  {
    label: "Work Queues",
    items: [
      { route: "review", label: "Review Queue", Icon: InboxIcon, count: "pending", countTone: "amber" },
      { route: "fallouts", label: "Fallouts", Icon: AlertIcon, count: "fallouts", countTone: "red" },
      { route: "sent", label: "Sent Emails", Icon: SendIcon },
    ],
  },
  {
    label: "Systems",
    items: [
      { route: "servicenow", label: "ServiceNow Checks", Icon: DatabaseIcon },
      { route: "sharepoint", label: "SharePoint Tracker", Icon: ListIcon },
      { route: "templates", label: "Email Templates", Icon: FileIcon },
    ],
  },
  { label: "Settings", items: [{ route: "audit", label: "Audit Log", Icon: ListIcon }] },
];

export function Sidebar({ active, counts }) {
  return (
    <aside className="sidebar">
      <div className="sidebar-brand">
        {/* On a white plate so the logo's yellow / orange mark stays visible on the yellow sidebar. */}
        <div className="sidebar-logo-plate">
          <img className="sidebar-logo" src="/brightspeed-logo.png" alt="Brightspeed" />
        </div>
        <div className="sidebar-brand-tagline">DIA · EMAIL AUTOMATION</div>
      </div>
      <nav className="sidebar-nav" aria-label="Main">
        {GROUPS.map((group) => (
          <div key={group.label}>
            <div className="sidebar-group-label">{group.label}</div>
            {group.items.map(({ route, label, Icon, count, countTone }) => {
              const value = count ? counts?.[count] : 0;
              return (
                <a
                  key={route}
                  href={`#/${route === "dashboard" ? "" : route}`}
                  className={`sidebar-nav-item ${active === route ? "active" : ""}`}
                  aria-current={active === route ? "page" : undefined}
                >
                  <Icon size={17} />
                  <span className="grow">{label}</span>
                  {value > 0 && (
                    <span className={`nav-count ${countTone}`} aria-label={`${value} open`}>
                      {value}
                    </span>
                  )}
                </a>
              );
            })}
          </div>
        ))}
      </nav>
    </aside>
  );
}
