import {
  useState,
  useRef,
  useEffect,
  useLayoutEffect,
  useImperativeHandle,
  useMemo,
  useCallback,
  type RefObject,
} from "react";
import { useTranslation } from "react-i18next";
import { Outline } from "./Outline";
import { ListTree, ChevronLeft, ChevronRight, Minus, Plus, Download } from "lucide-react";
import {
  GlobalWorkerOptions,
  PDFDataRangeTransport,
  getDocument,
  type PDFDocumentProxy,
  type RenderTask,
  type PDFPageProxy,
} from "pdfjs-dist";
import worker from "pdfjs-dist/build/pdf.worker.min.mjs?url";
import { artifact, type Job, type View } from "./api";
import {
  mappedViews,
  pageForView,
  visibleRange,
  pagePosition,
  pageOffsets,
  pageTop,
  type PageTarget,
} from "./mapping";

GlobalWorkerOptions.workerSrc = worker;
const resource = (name: string) => new URL("pdfjs/" + name + "/", document.baseURI).href;

// File sizes come from the committed manifest. Start large documents with a byte range
// instead of sending a full GET first and aborting it after the response headers arrive.
class FileRanges extends PDFDataRangeTransport {
  private readonly controller = new AbortController();
  constructor(
    private url: string,
    length: number,
    private fallback: () => void,
  ) {
    super(length, null, true);
  }

  override requestDataRange(begin: number, end: number) {
    const signal = this.controller.signal;
    if (signal.aborted) return;
    const interval = `${begin}-${end - 1}`;
    fetch(this.url, {
      headers: { Range: `bytes=${interval}` },
      credentials: "same-origin",
      signal,
    })
      .then(async (response) => {
        if (
          response.status !== 206 ||
          response.headers.get("Content-Range") !== `bytes ${interval}/${this.length}`
        ) {
          await response.body?.cancel();
          throw new Error("range_unavailable");
        }
        const chunk = new Uint8Array(await response.arrayBuffer());
        if (chunk.byteLength !== end - begin) throw new Error("range_incomplete");
        if (!signal.aborted) this.onDataRange(begin, chunk);
      })
      .catch(() => {
        if (!signal.aborted) {
          this.abort();
          this.fallback();
        }
      });
  }

  override abort() {
    this.controller.abort();
  }
}

function Sheet({
  pdf,
  target,
  width,
  height,
  offset,
  index,
  measure,
}: {
  pdf: PDFDocumentProxy;
  target: PageTarget;
  width: number;
  height: number;
  offset: number;
  index: number;
  measure: (index: number, aspect: number) => void;
}) {
  const ref = useRef<HTMLCanvasElement>(null);
  const { t } = useTranslation();
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    const canvas = ref.current!;
    let active = true;
    let render: RenderTask | undefined;
    let sheet: PDFPageProxy | undefined;
    setFailed(false);
    async function draw() {
      sheet = await pdf.getPage(target.page);
      if (!active) return;
      const base = sheet.getViewport({ scale: 1 });
      const parts = target.side === "full" ? 1 : 2;
      const aspect = (base.height / base.width) * parts;
      if (Math.max(1, Math.round(width * aspect)) !== height) {
        measure(index, aspect);
        return;
      }
      const cssScale = Math.min((width * parts) / base.width, height / base.height);
      const ratio = Math.min(window.devicePixelRatio || 1, 2, Math.sqrt(10_000_000 / (width * height)));
      const viewport = sheet.getViewport({ scale: cssScale * ratio });
      canvas.width = Math.ceil(viewport.width / parts);
      canvas.height = Math.ceil(viewport.height);
      canvas.style.width = viewport.width / parts / ratio + "px";
      canvas.style.height = viewport.height / ratio + "px";
      render = sheet.render({
        canvas,
        viewport,
        transform: target.side === "right" ? [1, 0, 0, 1, -viewport.width / 2, 0] : undefined,
      });
      await render.promise;
      render = undefined;
      if (active) {
        // The canvas now owns the pixels. Release page-local decoded bitmaps
        // and draw commands even while adjacent canvases remain on screen.
        sheet.cleanup();
        sheet = undefined;
        canvas.dataset.rendered = "true";
      }
    }
    draw().catch(() => {
      if (active) setFailed(true);
    });
    return () => {
      active = false;
      render?.cancel();
      sheet?.cleanup();
      canvas.width = canvas.height = 0;
      delete canvas.dataset.rendered;
    };
  }, [pdf, target.page, target.side, width, height, index, measure]);
  return (
    <div className="sheet" style={{ top: offset, width, height }} data-page={target.page}>
      {failed && <p>{t("pdfError")}</p>}
      <canvas ref={ref} aria-label={String(target.page)} />
    </div>
  );
}

type Position = { position: number; count: number };
type Move = (position: number, synced?: boolean) => void;
interface PaneProps {
  url: string;
  lowBandwidth: boolean;
  bytes?: number;
  pages?: PageTarget[];
  zoom: number;
  initialPage: number;
  scroller: RefObject<Move | null>;
  onPosition: (data: Position) => void;
  loaded?: (pdf?: PDFDocumentProxy) => void;
  label: string;
}

function Pane({
  url,
  bytes,
  lowBandwidth,
  pages,
  zoom,
  initialPage,
  scroller,
  onPosition,
  loaded,
  label,
}: PaneProps) {
  const [pdf, setPdf] = useState<PDFDocumentProxy>();
  const [useNative, setUseNative] = useState(false);
  const [failed, setFailed] = useState(false);
  const [size, setSize] = useState({ width: 0, height: 0 });
  const [top, setTop] = useState(0);
  const pane = useRef<HTMLDivElement>(null);
  const [measured, setMeasured] = useState(new Map<number, number>());
  const measure = useCallback((index: number, ratio: number) => {
    setMeasured((previous) => new Map(previous).set(index, ratio));
  }, []);
  const [aspect, setAspect] = useState(1.4);
  const { t } = useTranslation();
  useLayoutEffect(() => {
    const observer = new ResizeObserver(([entry]) =>
      setSize({ width: entry.contentRect.width, height: entry.contentRect.height }),
    );
    observer.observe(pane.current!);
    return () => observer.disconnect();
  }, []);
  useEffect(() => {
    setMeasured(new Map());
    silentTop.current = null;
    let live = true;
    setFailed(false);
    setPdf(undefined);
    const range =
      !useNative && bytes && bytes > 2 * 1024 * 1024
        ? new FileRanges(url, bytes, () => {
            if (live) setUseNative(true);
          })
        : undefined;
    const loading = getDocument({
      ...(range ? { range } : { url }),
      cMapUrl: resource("cmaps"),
      cMapPacked: true,
      standardFontDataUrl: resource("standard_fonts"),
      wasmUrl: resource("wasm"),
      iccUrl: resource("iccs"),
      withCredentials: true,
      disableAutoFetch: true,
      disableStream: true,
      // Avoid extra range requests on small files and after a transport fallback.
      rangeChunkSize: (range && lowBandwidth ? 16 : 32) * 1024,
    });
    loading.promise
      .then(async (doc) => {
        if (!live) return;
        // Opening a review link can start far beyond the first source page.
        const target = pages?.[initialPage - 1];
        const first = await doc.getPage(target?.page ?? initialPage);
        const box = first.getViewport({ scale: 1 });
        if (live) {
          setAspect((box.height / box.width) * (target && target.side !== "full" ? 2 : 1));
          setPdf(doc);
          loaded?.(doc);
        }
      })
      .catch(() => {
        if (live) {
          if (range) setUseNative(true);
          else setFailed(true);
        }
      });
    return () => {
      live = false;
      loaded?.();
      range?.abort();
      void loading.destroy().catch(() => {});
    };
  }, [url, pages, bytes, lowBandwidth, initialPage, useNative, loaded]);
  const count = pdf ? (pages?.length ?? pdf.numPages) : 0;
  const width = Math.max(1, Math.floor((size.width - 32) * zoom));
  const offsets = useMemo(
    () => pageOffsets(count, width, aspect, measured),
    [count, width, aspect, measured],
  );
  const { first, last } = visibleRange(offsets, top, size.height, top > 0 ? 1 : 0);
  const anchor = useRef(initialPage - 1);
  const silentTop = useRef<number | null>(null);
  const move = useCallback(
    (position: number, synced = false) => {
      anchor.current = position;
      if (!count || !size.width) return;
      const box = pane.current!;
      const target = pageTop(offsets, position);
      const previous = box.scrollTop;
      if (Math.abs(previous - target) > 0.5) {
        box.scrollTop = target;
        // A clamped or rounded no-op will not dispatch a scroll event.
        if (box.scrollTop !== previous) silentTop.current = box.scrollTop;
      }
      setTop(box.scrollTop);
      if (!synced) onPosition({ position: pagePosition(offsets, box.scrollTop), count });
    },
    [count, size.width, offsets, onPosition],
  );
  useImperativeHandle(scroller, () => move, [move]);
  useLayoutEffect(() => {
    move(anchor.current);
  }, [move, size.height]);
  return (
    <div
      className="pane"
      ref={pane}
      data-stride={offsets[1]}
      aria-label={label}
      onScroll={(e) => {
        if (!count) return;
        const current = e.currentTarget.scrollTop;
        const echo = current === silentTop.current;
        silentTop.current = null;
        if (echo) return;
        const position = pagePosition(
          offsets,
          Math.max(0, Math.min(current, e.currentTarget.scrollHeight - e.currentTarget.clientHeight)),
        );
        anchor.current = position;
        setTop(current);
        onPosition({ position, count });
      }}
    >
      {failed ? (
        <div className="empty">{t("pdfError")}</div>
      ) : !pdf ? (
        <div className="empty">{t("loading")}…</div>
      ) : (
        <div
          className="paper"
          style={{
            height: Math.max(offsets[count] + 16, offsets[count - 1] + size.height),
            width: width + 32,
          }}
        >
          {size.width > 0 &&
            Array.from({ length: Math.max(0, last - first) }, (_, i) => i + first).map((index) => (
              <Sheet
                key={index}
                pdf={pdf}
                width={width}
                height={offsets[index + 1] - offsets[index] - 16}
                offset={offsets[index] + 16}
                index={index}
                measure={measure}
                target={pages?.[index] ?? { page: index + 1, side: "full" }}
              />
            ))}
        </div>
      )}
    </div>
  );
}

export default function Reader({
  job,
  startPage = 1,
  lowBandwidth,
}: {
  job: Job;
  startPage?: number;
  lowBandwidth: boolean;
}) {
  const { t } = useTranslation();
  const mapped = useMemo(() => mappedViews(job), [job]);
  const choices: View[] = ["source"];
  if (mapped.original.length) choices.unshift("compare");
  for (const file of job.manifest) if (file.kind !== "glossary") choices.push(file.kind);
  const [view, setView] = useState<View>(mapped.original.length ? "compare" : mapped.kind);
  const [outlineOpen, setOutlineOpen] = useState(false);
  const [documentPdf, setDocumentPdf] = useState<PDFDocumentProxy>();
  const reader = useRef<HTMLDivElement>(null);
  const [zoom, setZoom] = useState(1);
  const [initialPage, setInitialPage] = useState(startPage);
  const [pos, setPos] = useState<Position>({ position: 0, count: 0 });
  const left = useRef<Move>(null);
  const right = useRef<Move>(null);
  const syncLeft = useCallback((state: Position) => {
    setPos(state);
    right.current?.(state.position, true);
  }, []);
  const syncRight = useCallback((state: Position) => {
    setPos(state);
    left.current?.(state.position, true);
  }, []);
  const source = artifact(job, "source", true);
  const translated = artifact(job, mapped.kind, true);
  const sourceSize = job.input_manifest.find((item) => item.filename === "source.pdf")?.size;
  const fileSize = (kind: View) =>
    kind === "source" ? sourceSize : job.manifest.find((item) => item.kind === kind)?.size;
  const current = Math.min(pos.count, Math.floor(pos.position + 0.01) + 1);
  useEffect(() => {
    function key(event: KeyboardEvent) {
      if (
        !pos.count ||
        event.defaultPrevented ||
        event.isComposing ||
        event.altKey ||
        event.ctrlKey ||
        event.metaKey ||
        !(event.target instanceof HTMLElement) ||
        event.target.closest("input, textarea, select, [contenteditable]") ||
        event.target.closest("dialog") !== reader.current?.closest("dialog")
      )
        return;
      switch (event.key) {
        case "ArrowLeft":
          if (current > 1) left.current?.(current - 2);
          break;
        case "ArrowRight":
          if (current < pos.count) left.current?.(current);
          break;
        case "+":
        case "=":
          setZoom((value) => Math.min(2, value + 0.2));
          break;
        case "-":
          setZoom((value) => Math.max(0.6, value - 0.2));
          break;
        default:
          return;
      }
      event.preventDefault();
    }
    document.addEventListener("keydown", key);
    return () => document.removeEventListener("keydown", key);
  }, [current, pos.count]);
  function switchTo(choice: View) {
    if (choice === view) return;
    setInitialPage(pageForView(job, view, current, choice));
    setPos({ position: 0, count: 0 });
    setOutlineOpen(false);
    setView(choice);
  }
  return (
    <div className="reader" ref={reader} tabIndex={-1}>
      <div className="reader-tools">
        <div className="filters">
          <button
            aria-label={t("outline")}
            aria-expanded={outlineOpen}
            disabled={!documentPdf}
            onClick={() => setOutlineOpen((open) => !open)}
          >
            <ListTree size={18} />
          </button>
          {choices.map((choice) => (
            <button key={choice} aria-pressed={view === choice} onClick={() => switchTo(choice)}>
              {t(choice)}
            </button>
          ))}
        </div>
        <div className="row">
          <button
            className="icon"
            disabled={current <= 1}
            aria-label={t("previous")}
            onClick={() => left.current?.(current - 2)}
          >
            <ChevronLeft />
          </button>
          <label className="page-jump">
            <input
              key={current}
              aria-label={t("pageNumber")}
              inputMode="numeric"
              disabled={!pos.count}
              defaultValue={current || ""}
              onFocus={(event) => event.target.select()}
              onKeyDown={(event) => {
                if (event.key === "Enter" && !event.nativeEvent.isComposing) {
                  event.preventDefault();
                  reader.current?.focus({ preventScroll: true });
                }
              }}
              onBlur={(event) => {
                const value = Number(event.target.value);
                const page =
                  Number.isInteger(value) && value >= 1 && value <= pos.count ? value : current;
                event.target.value = String(page);
                left.current?.(page - 1);
              }}
            />
            <small>/ {pos.count}</small>
          </label>
          <button
            className="icon"
            disabled={current >= pos.count}
            aria-label={t("next")}
            onClick={() => left.current?.(current)}
          >
            <ChevronRight />
          </button>
        </div>
        <div className="row">
          <button
            className="icon"
            aria-label={t("zoomOut")}
            disabled={zoom <= 0.6}
            onClick={() => setZoom(Math.max(0.6, zoom - 0.2))}
          >
            <Minus />
          </button>
          <small>{Math.round(zoom * 100)}%</small>
          <button
            className="icon"
            aria-label={t("zoomIn")}
            disabled={zoom >= 2}
            onClick={() => setZoom(Math.min(2, zoom + 0.2))}
          >
            <Plus />
          </button>
          <a
            className="icon"
            aria-label={t("download")}
            href={artifact(job, view === "compare" ? mapped.kind : view)}
            download
          >
            <Download />
          </a>
        </div>
      </div>
      <div className="reader-body">
        {outlineOpen && documentPdf && (
          <Outline
            pdf={documentPdf}
            pages={view === "compare" ? mapped.translated : undefined}
            jump={(index) => {
              left.current?.(index);
              if (window.matchMedia("(max-width: 760px)").matches) setOutlineOpen(false);
            }}
          />
        )}
        <div className="panes" key={view}>
          {view === "compare" ? (
            <>
              <Pane
                url={source}
                lowBandwidth={lowBandwidth}
                bytes={sourceSize}
                pages={mapped.original}
                zoom={zoom}
                initialPage={initialPage}
                label={t("source")}
                scroller={left}
                onPosition={syncLeft}
              />
              <Pane
                loaded={setDocumentPdf}
                url={translated}
                lowBandwidth={lowBandwidth}
                bytes={fileSize(mapped.kind)}
                pages={mapped.translated}
                zoom={zoom}
                initialPage={initialPage}
                label={t("mono")}
                scroller={right}
                onPosition={syncRight}
              />
            </>
          ) : (
            <Pane
              loaded={setDocumentPdf}
              url={artifact(job, view, true)}
              lowBandwidth={lowBandwidth}
              bytes={fileSize(view)}
              zoom={zoom}
              initialPage={initialPage}
              label={t(view)}
              scroller={left}
              onPosition={setPos}
            />
          )}
        </div>
      </div>
    </div>
  );
}
