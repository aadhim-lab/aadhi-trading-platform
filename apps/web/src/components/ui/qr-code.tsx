import QRCode from "qrcode";

/**
 * A QR code drawn in the page as SVG. The text never leaves the browser. It is always
 * black on white, whatever the theme, because that is what phone cameras read best.
 */
export function QrCode({ text, label, size = 192 }: { text: string; label: string; size?: number }) {
  const { modules } = QRCode.create(text, { errorCorrectionLevel: "M" });
  const quiet = 4;
  const count = modules.size;
  let path = "";
  for (let row = 0; row < count; row += 1) {
    for (let column = 0; column < count; column += 1) {
      if (modules.data[row * count + column]) path += `M${column + quiet} ${row + quiet}h1v1h-1z`;
    }
  }
  const span = count + quiet * 2;
  return (
    <svg
      role="img"
      aria-label={label}
      width={size}
      height={size}
      viewBox={`0 0 ${span} ${span}`}
      shapeRendering="crispEdges"
      className="rounded-lg"
    >
      <rect width={span} height={span} fill="white" />
      <path d={path} fill="black" />
    </svg>
  );
}
