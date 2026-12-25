import { useEffect, useState } from "react";
import AdminConsole from "./AdminConsole";
import DemoPortal from "./DemoPortal";
import DeveloperPortal from "./DeveloperPortal";
import LandingPage from "./LandingPage";

function normalizeRoute(pathname: string): "/" | "/demo/" | "/developer/" | "/dashboard/" {
  if (pathname.startsWith("/demo")) return "/demo/";
  if (pathname.startsWith("/developer")) return "/developer/";
  if (pathname.startsWith("/dashboard")) return "/dashboard/";
  return "/";
}

export default function App() {
  const [route, setRoute] = useState(() => normalizeRoute(window.location.pathname));

  useEffect(() => {
    const onPop = () => setRoute(normalizeRoute(window.location.pathname));
    window.addEventListener("popstate", onPop);
    return () => window.removeEventListener("popstate", onPop);
  }, []);

  const navigate = (target: string) => {
    if (window.location.pathname !== target) {
      window.history.pushState({}, "", target);
    }
    setRoute(normalizeRoute(target));
    window.scrollTo({ top: 0, behavior: "instant" });
  };

  return (
    <div className="platform-frame">
      <header className="platform-nav">
        <div className="platform-nav-inner">
          <button type="button" className="brand-btn" onClick={() => navigate("/")}>
            <span className="brand-dot" aria-hidden="true" />
            <strong>Tomato</strong>
            <span className="brand-sub">AI Platform</span>
          </button>
          <nav className="platform-links" aria-label="Primary navigation">
            <button type="button" className={route === "/" ? "nav-link active" : "nav-link"} onClick={() => navigate("/")}>Home</button>
            <button type="button" className={route === "/demo/" ? "nav-link active" : "nav-link"} onClick={() => navigate("/demo/")}>Explore Demo</button>
            <button type="button" className={route === "/developer/" ? "nav-link active" : "nav-link"} onClick={() => navigate("/developer/")}>Developer</button>
            <button type="button" className={route === "/dashboard/" ? "nav-link active" : "nav-link"} onClick={() => navigate("/dashboard/")}>Admin Console</button>
            <a className="nav-link" href="https://github.com/Onkarsawant13/Tomato_AI_Platform" target="_blank" rel="noreferrer">GitHub ↗</a>
          </nav>
        </div>
      </header>

      <main className="shell">
        {route === "/" && <LandingPage navigate={navigate} />}
        {route === "/demo/" && <DemoPortal navigate={navigate} />}
        {route === "/developer/" && <DeveloperPortal />}
        {route === "/dashboard/" && <AdminConsole />}
      </main>

      <footer className="platform-footer">
        <span>Tomato AI Platform · AccioJob AI Engineer Hackathon · OpenAI-Compatible LLM Gateway</span>
        <span>Reference costs use published standard rates, not actual free-tier bills.</span>
      </footer>
    </div>
  );
}
