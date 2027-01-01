import { Empty } from "../app/ui";

// WP-05 owns the component behind @analytics. Importing it before it lands would break the build,
// so phase 6 mounts it here and fetches the comparison.
export const Analytics = () => (
  <Empty title="Analytics is not connected yet">
    <p>Policy comparisons appear here once the WP-05 component is merged.</p>
  </Empty>
);
