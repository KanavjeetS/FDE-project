import { formatValue, labelFor } from "../format";

// Accessible table for rows whose columns come from the API. Every table has a caption and
// <th scope="col"> headers. Object cells are written out as "key: value" text.

export interface DataTableProps {
  caption: string;
  rows: readonly Record<string, unknown>[];
  emptyText: string;
}

export function DataTable({ caption, rows, emptyText }: DataTableProps) {
  if (rows.length === 0) {
    return <p>{emptyText}</p>;
  }
  const keys = Object.keys(rows[0] ?? {});
  return (
    <table className="data-table">
      <caption>{caption}</caption>
      <thead>
        <tr>
          {keys.map((key) => (
            <th key={key} scope="col">
              {labelFor(key)}
            </th>
          ))}
        </tr>
      </thead>
      <tbody>
        {rows.map((row, index) => (
          <tr key={typeof row.id === "string" ? row.id : `row-${String(index)}`}>
            {keys.map((key) => (
              <td key={key}>{formatValue(row[key])}</td>
            ))}
          </tr>
        ))}
      </tbody>
    </table>
  );
}
