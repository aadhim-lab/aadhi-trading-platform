import type { ReactNode } from "react";
import { cn } from "@/lib/cn";

export interface Column<Row> {
  key: string;
  header: string;
  cell: (row: Row) => ReactNode;
  /** Figures are right-aligned so decimal points line up. */
  numeric?: boolean;
  /** The column that names the row. It becomes the card heading on a phone. */
  primary?: boolean;
}

/**
 * One set of rows shown two ways: a table from tablet width up, and a stack of labelled
 * cards on a phone. A wide table is never squeezed onto a small screen.
 */
export function DataList<Row>({
  caption,
  columns,
  rows,
  rowKey,
}: {
  caption: string;
  columns: ReadonlyArray<Column<Row>>;
  rows: readonly Row[];
  rowKey: (row: Row) => string;
}) {
  const primary = columns.find((column) => column.primary) ?? columns[0];
  return (
    <>
      {/* "relative" keeps the text for screen readers inside the box that scrolls, so it cannot widen the page. */}
      <div className="relative hidden overflow-x-auto md:block">
        <table className="w-full border-collapse text-sm">
          <caption className="sr-only">{caption}</caption>
          <thead>
            <tr className="border-b border-line text-left text-xs text-fg-muted">
              {columns.map((column) => (
                <th
                  key={column.key}
                  scope="col"
                  className={cn("px-4 py-2 font-medium whitespace-nowrap", column.numeric && "text-right")}
                >
                  {column.header}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr key={rowKey(row)} className="border-b border-line last:border-0 hover:bg-subtle">
                {columns.map((column) => (
                  <td key={column.key} className={cn("px-4 py-2.5 align-top", column.numeric && "num text-right")}>
                    {column.cell(row)}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <ul aria-label={caption} className="divide-y divide-line md:hidden">
        {rows.map((row) => (
          <li key={rowKey(row)} className="space-y-2 px-4 py-3">
            {primary ? <div className="text-sm font-semibold">{primary.cell(row)}</div> : null}
            <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
              {columns
                .filter((column) => column !== primary)
                .map((column) => (
                  <div key={column.key} className="col-span-2 grid grid-cols-subgrid">
                    <dt className="text-fg-muted">{column.header}</dt>
                    <dd className={cn("min-w-0 text-right", column.numeric && "num")}>{column.cell(row)}</dd>
                  </div>
                ))}
            </dl>
          </li>
        ))}
      </ul>
    </>
  );
}
