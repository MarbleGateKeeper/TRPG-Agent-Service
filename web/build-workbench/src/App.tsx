import { lazy, Suspense, type ReactNode } from "react";
import { Outlet, RouterProvider, createBrowserRouter, useLocation } from "react-router-dom";

import HomePage from "./components/HomePage.tsx";
import InteractionProviders from "./components/foundation/InteractionProviders.tsx";
import { workbenchCopy } from "./copy.ts";
import { parseAppRoute } from "./routing.ts";

const PlatformRoutes = lazy(() => import("./routes/PlatformRoutes.tsx"));
const WorkbenchRoute = lazy(() => import("./routes/WorkbenchRoute.tsx"));

export default function App() {
  return <RouterProvider router={router} />;
}

function InteractionRoot() {
  return (
    <InteractionProviders>
      <Outlet />
    </InteractionProviders>
  );
}

function RouteLoadingGuard() {
  return (
    <main className="screen-guard" role="status">
      <p>{workbenchCopy.routeLoading}</p>
    </main>
  );
}

function LazyRoute({ children }: { children: ReactNode }) {
  return <Suspense fallback={<RouteLoadingGuard />}>{children}</Suspense>;
}

function WorkbenchRouteGuard() {
  const location = useLocation();
  const route = parseAppRoute(location.pathname);
  return route.kind === "workbench"
    ? <LazyRoute><WorkbenchRoute /></LazyRoute>
    : <HomePage />;
}

const router = createBrowserRouter([{
  element: <InteractionRoot />,
  children: [
    { path: "/", element: <HomePage /> },
    {
      path: "/platform/*",
      element: <LazyRoute><PlatformRoutes /></LazyRoute>,
    },
    {
      path: "/build-workbench/:sessionId",
      element: <WorkbenchRouteGuard />,
    },
    { path: "*", element: <HomePage /> },
  ],
}]);
