import { StrictMode } from "react";
import { createRoot } from "react-dom/client";

import { App } from "./app/App";
import { createQueryClient } from "./app/queryClient";
import "./styles.css";

// One QueryClient for the lifetime of the page.
const queryClient = createQueryClient();

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App client={queryClient} />
  </StrictMode>,
);
