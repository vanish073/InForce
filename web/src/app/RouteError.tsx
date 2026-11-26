import { Link, isRouteErrorResponse, useRouteError } from "react-router";

import { EmptyState } from "../ui";

export function RouteError() {
  const error = useRouteError();
  const notFound = isRouteErrorResponse(error) && error.status === 404;
  return (
    <EmptyState
      role="alert"
      title={notFound ? "Page not found" : "Something went wrong"}
      description={notFound ? "There is nothing at this address." : error instanceof Error ? error.message : undefined}
      action={<Link to="/documents">All documents</Link>}
    />
  );
}

export function NotFound() {
  return <EmptyState title="Page not found" description="There is nothing at this address." action={<Link to="/documents">All documents</Link>} />;
}
