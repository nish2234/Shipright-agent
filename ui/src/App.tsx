import { Link, NavLink, Route, Routes } from "react-router-dom";
import { EmptyState } from "./components/EmptyState";
import { Icon, type IconName } from "./components/Icon";
import { CasesPage } from "./pages/CasesPage";
import { ChatPage } from "./pages/ChatPage";
import { EvalsPage } from "./pages/EvalsPage";
import { ReviewPage } from "./pages/ReviewPage";

const links: { to: string; label: string; icon: IconName; end: boolean }[] = [
  { to: "/", label: "Chat", icon: "chat", end: true },
  { to: "/review", label: "Review", icon: "review", end: false },
  { to: "/cases", label: "Cases", icon: "cases", end: false },
  { to: "/evals", label: "Evals", icon: "evals", end: false },
];

export function App() {
  return (
    <div className="app">
      <a className="skip-link" href="#main">Skip to content</a>
      <header className="rail">
        <Link to="/" className="brand" aria-label="ShipRight Ops Agent home">
          <span className="brand__mark"><Icon name="parcel" size={22} /></span>
          <span className="brand__name">ShipRight</span>
        </Link>
        <nav className="nav" aria-label="Primary">
          {links.map((l) => (
            <NavLink key={l.to} to={l.to} end={l.end}
                     className={({ isActive }) => `nav__link${isActive ? " nav__link--active" : ""}`}>
              <Icon name={l.icon} size={18} /> {l.label}
            </NavLink>
          ))}
        </nav>
        <div className="rail__foot">
          <p className="rail__motto">The model proposes. Code decides.</p>
        </div>
      </header>
      <div className="stage">
        <main id="main" className="main">
          <Routes>
            <Route path="/" element={<ChatPage />} />
            <Route path="/review" element={<ReviewPage />} />
            <Route path="/review/:caseId" element={<ReviewPage />} />
            <Route path="/cases" element={<CasesPage />} />
            <Route path="/evals" element={<EvalsPage />} />
            <Route path="*" element={
              <EmptyState title="Page not found"><Link className="link" to="/">Back to chat</Link></EmptyState>
            } />
          </Routes>
        </main>
      </div>
    </div>
  );
}
