import { NavLink, Route, Routes } from "react-router";
import { EvalsPage } from "./pages/EvalsPage";
import { IncidentDetailPage } from "./pages/IncidentDetailPage";
import { IncidentListPage } from "./pages/IncidentListPage";

export function App() {
  return (
    <>
      <a className="skip-link" href="#main">
        Skip to content
      </a>
      <header className="site-header">
        <span className="brand">Faultline</span>
        <nav aria-label="Main">
          <NavLink to="/" end>
            Incidents
          </NavLink>
          <NavLink to="/evals">Evals</NavLink>
        </nav>
      </header>
      <main id="main">
        <Routes>
          <Route path="/" element={<IncidentListPage />} />
          <Route path="/incidents/:id" element={<IncidentDetailPage />} />
          <Route path="/evals" element={<EvalsPage />} />
          <Route path="*" element={<h1>Page not found</h1>} />
        </Routes>
      </main>
    </>
  );
}
