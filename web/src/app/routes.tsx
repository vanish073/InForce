import { Navigate, type RouteObject } from "react-router";

import { DocumentListPage } from "../features/documents/DocumentListPage";
import { DocumentPage } from "../features/documents/DocumentPage";
import { NotFound, RouteError } from "./RouteError";
import { Shell } from "./Shell";

export const routes: RouteObject[] = [
  {
    path: "/",
    element: <Shell />,
    errorElement: <RouteError />,
    children: [
      { index: true, element: <Navigate to="/documents" replace /> },
      { path: "documents", element: <DocumentListPage /> },
      // Document ids contain "/" (ecfr:31/1010.230@2016-12-23): the splat holds the whole id.
      { path: "documents/*", element: <DocumentPage /> },
      { path: "*", element: <NotFound /> },
    ],
  },
];
