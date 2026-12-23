import Link from "next/link";
import { PublicFrame } from "@/components/shell/public-frame";
import { copy } from "@/lib/copy";

export default function NotFound() {
  return (
    <PublicFrame title="Page not found">
      <p className="mb-4 text-sm text-fg-muted">There is nothing at this address.</p>
      <Link href="/" className="text-sm font-medium text-accent-text underline underline-offset-4">
        Go to {copy.home}
      </Link>
    </PublicFrame>
  );
}
