import { createRootRoute, Outlet } from "@tanstack/react-router";
import { NewsTicker } from "@/components/prumo/NewsTicker";

export const Route = createRootRoute({
  component: () => (
    <>
      <Outlet />
      <NewsTicker />
    </>
  ),
});
