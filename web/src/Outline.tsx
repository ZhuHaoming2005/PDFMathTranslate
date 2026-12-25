import { useEffect, useRef, useState } from "react";
import { ChevronDown, ChevronRight } from "lucide-react";
import { useTranslation } from "react-i18next";
import type { PDFDocumentProxy } from "pdfjs-dist";
import type { PageTarget } from "./mapping";

type Bookmark = Awaited<ReturnType<PDFDocumentProxy["getOutline"]>>[number];

function BookmarkItem({ item, follow }: { item: Bookmark; follow: (dest: Bookmark["dest"]) => void }) {
  const [expanded, setExpanded] = useState(false);
  const { t } = useTranslation();
  const title = item.title || t("outline");
  return (
    <li>
      <div className="bookmark">
        {item.items.length > 0 && (
          <button
            aria-label={t("toggleSection", { title })}
            aria-expanded={expanded}
            onClick={() => setExpanded(!expanded)}
          >
            {expanded ? <ChevronDown size={16} /> : <ChevronRight size={16} />}
          </button>
        )}
        <button disabled={!item.dest} onClick={() => follow(item.dest)}>
          {title}
        </button>
      </div>
      {expanded && (
        <ul>
          {item.items.map((child: Bookmark, i) => (
            <BookmarkItem key={i} item={child} follow={follow} />
          ))}
        </ul>
      )}
    </li>
  );
}

export function Outline({
  pdf,
  pages,
  jump,
}: {
  pdf: PDFDocumentProxy;
  pages?: PageTarget[];
  jump: (index: number) => void;
}) {
  const { t } = useTranslation();
  const [items, setItems] = useState<Bookmark[]>();
  const [error, setError] = useState("");
  const version = useRef(0);
  useEffect(() => {
    let live = true;
    setItems(undefined);
    setError("");
    pdf
      .getOutline()
      .then((result) => {
        if (live) setItems(result ?? []);
      })
      .catch(() => {
        if (live) setError("pdfError");
      });
    return () => {
      live = false;
      version.current++;
    };
  }, [pdf]);

  async function follow(dest: Bookmark["dest"]) {
    const request = ++version.current;
    setError("");
    try {
      const target = typeof dest === "string" ? await pdf.getDestination(dest) : dest;
      const ref = target?.[0];
      if (ref == null) throw new Error();
      const page = typeof ref === "number" ? ref : await pdf.getPageIndex(ref);
      if (!Number.isInteger(page) || page < 0 || page >= pdf.numPages) throw new Error();
      const index = pages ? pages.findIndex((item) => item.page === page + 1) : page;
      if (index < 0) throw new Error();
      if (request === version.current) jump(index);
    } catch {
      if (request === version.current) setError("badBookmark");
    }
  }

  return (
    <nav className="outline" aria-label={t("outline")}>
      {error && <p role="alert">{t(error)}</p>}
      {!items && !error && t("loading")}
      {items?.length === 0 && <p>{t("noOutline")}</p>}
      {items && (
        <ul>
          {items.map((item, i) => (
            <BookmarkItem key={i} item={item} follow={follow} />
          ))}
        </ul>
      )}
    </nav>
  );
}
