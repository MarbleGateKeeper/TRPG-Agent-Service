import { useCallback, useEffect, useState } from "react";
import { Link, useLocation } from "react-router-dom";

import { platformAuth, type PlatformAccount } from "../api/platformAuth.ts";
import AccountPage from "../components/platform/AccountPage.tsx";
import AchievementsPage from "../components/platform/AchievementsPage.tsx";
import AuthorRecordsPage from "../components/platform/AuthorRecordsPage.tsx";
import CardLibraryPage from "../components/platform/CardLibraryPage.tsx";
import CardDetailPage from "../components/platform/CardDetailPage.tsx";
import CanonTreePage from "../components/platform/CanonTreePage.tsx";
import LoginPage from "../components/platform/LoginPage.tsx";
import PersonalRecordPage from "../components/platform/PersonalRecordPage.tsx";
import ReleaseConfirmationPage from "../components/platform/ReleaseConfirmationPage.tsx";
import SeriesHomePage from "../components/platform/SeriesHomePage.tsx";
import TableRecordPage from "../components/platform/TableRecordPage.tsx";
import TablesPage from "../components/platform/TablesPage.tsx";
import WorksPage from "../components/platform/WorksPage.tsx";
import { workbenchCopy } from "../copy.ts";
import { canAccessPlatformPage, parseAppRoute, routeInstanceKey } from "../routing.ts";

type PlatformAuthState =
  | { status: "loading"; account: null }
  | { status: "unauthenticated"; account: null }
  | { status: "authenticated"; account: PlatformAccount };

export default function PlatformRoutes() {
  const copy = workbenchCopy.platform;
  const [auth, setAuth] = useState<PlatformAuthState>({ status: "loading", account: null });

  useEffect(() => {
    let cancelled = false;
    document.title = copy.eyebrow;
    platformAuth.me().then(
      (account) => {
        if (!cancelled) {
          setAuth({ status: "authenticated", account });
        }
      },
      () => {
        if (!cancelled) {
          setAuth({ status: "unauthenticated", account: null });
        }
      },
    );
    return () => {
      cancelled = true;
    };
  }, [copy.eyebrow]);

  if (auth.status === "loading") {
    return <main className="screen-guard" role="status"><p>{copy.loading}</p></main>;
  }
  if (auth.account === null) {
    return (
      <LoginPage
        onAuthenticated={(account) => setAuth({ status: "authenticated", account })}
      />
    );
  }
  return <AuthenticatedPlatformRoute account={auth.account} setAuth={setAuth} />;
}

function AuthenticatedPlatformRoute({
  account,
  setAuth,
}: {
  account: PlatformAccount;
  setAuth: (auth: PlatformAuthState) => void;
}) {
  const copy = workbenchCopy.platform;
  const location = useLocation();
  const route = parseAppRoute(location.pathname);
  const accountChanged = useCallback(
    (nextAccount: PlatformAccount) => setAuth({ status: "authenticated", account: nextAccount }),
    [setAuth],
  );
  const loggedOut = useCallback(
    () => setAuth({ status: "unauthenticated", account: null }),
    [setAuth],
  );
  const showSeries = route.kind === "platform"
    && (route.page === "series" || route.page === "series-manage");

  return (
    <div className="platform-shell">
      <nav aria-label={copy.nav.label} className="platform-nav">
        <Link to="/platform">{copy.nav.account}</Link>
        <Link to="/platform/tables">{copy.nav.tables}</Link>
        <Link to="/platform/cards">{copy.nav.cards}</Link>
        <Link to="/platform/record">{copy.nav.records}</Link>
        {account.canCreate ? <Link to="/platform/works">{copy.nav.works}</Link> : null}
        {showSeries ? <Link to={location.pathname}>{copy.nav.series}</Link> : null}
      </nav>
      <PlatformContent
        account={account}
        accountChanged={accountChanged}
        loggedOut={loggedOut}
      />
    </div>
  );
}

function PlatformContent({
  account,
  accountChanged,
  loggedOut,
}: {
  account: PlatformAccount;
  accountChanged: (account: PlatformAccount) => void;
  loggedOut: () => void;
}) {
  const route = parseAppRoute(useLocation().pathname);
  const accountPage = (
    <AccountPage
      account={account}
      onAccountChange={accountChanged}
      onLoggedOut={loggedOut}
    />
  );
  if (route.kind !== "platform") {
    return accountPage;
  }
  if (route.page === "works") {
    return canAccessPlatformPage(route.page, account.canCreate)
      ? <WorksPage onLoggedOut={loggedOut} />
      : accountPage;
  }
  if (route.page === "release-confirmation") {
    return canAccessPlatformPage(route.page, account.canCreate) ? (
      <ReleaseConfirmationPage
        key={routeInstanceKey(route)}
        productType={route.productType}
        entityId={route.entityId}
        versionId={route.versionId}
        onLoggedOut={loggedOut}
      />
    ) : accountPage;
  }
  if (route.page === "tables") {
    return <TablesPage key={routeInstanceKey(route)} tableId={route.tableId} onLoggedOut={loggedOut} />;
  }
  if (route.page === "table-record") {
    return <TableRecordPage key={routeInstanceKey(route)} tableId={route.tableId} onLoggedOut={loggedOut} />;
  }
  if (route.page === "series") {
    return <SeriesHomePage key={routeInstanceKey(route)} seriesId={route.seriesId} onLoggedOut={loggedOut} />;
  }
  if (route.page === "series-manage") {
    return canAccessPlatformPage(route.page, account.canCreate) ? (
      <div className="platform-series-detail" key={routeInstanceKey(route)}>
        <CanonTreePage seriesId={route.seriesId} onLoggedOut={loggedOut} />
        <AchievementsPage seriesId={route.seriesId} onLoggedOut={loggedOut} />
      </div>
    ) : accountPage;
  }
  if (route.page === "cards") {
    return <CardLibraryPage onLoggedOut={loggedOut} />;
  }
  if (route.page === "card-detail") {
    return <CardDetailPage key={routeInstanceKey(route)} cardId={route.cardId} onLoggedOut={loggedOut} />;
  }
  if (route.page === "record") {
    return <PersonalRecordPage onLoggedOut={loggedOut} />;
  }
  if (route.page === "author-records") {
    return <AuthorRecordsPage key={routeInstanceKey(route)} scenarioId={route.scenarioId} onLoggedOut={loggedOut} />;
  }
  return accountPage;
}
