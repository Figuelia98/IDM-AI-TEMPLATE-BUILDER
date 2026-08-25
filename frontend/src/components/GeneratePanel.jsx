import { useState } from 'react';
import { FileUp, Loader2, Sparkles, FileCode2 } from 'lucide-react';

export default function GeneratePanel({ onGenerate, onExportTemplateXml, canExport, busy }) {
  const [file, setFile] = useState(null);

  return (
    <section className="panel h-full flex flex-col">
      <header className="border-b border-slate-100 px-4 py-3">
        <h3 className="flex items-center gap-1.5 text-sm font-semibold text-infor-navy">
          <Sparkles className="h-4 w-4 text-infor-blue" />
          Generate template
        </h3>
        <p className="mt-1 text-xs text-slate-500">
          Upload a demand or example (.docx, .xlsx, .pdf). The AI builds a new Word
          template bound to the loaded structure XML.
        </p>
      </header>

      <div className="min-h-0 flex-1 space-y-4 overflow-auto p-4">
        <label className="block cursor-pointer rounded-lg border-2 border-dashed border-slate-200 bg-slate-50 p-4 text-center hover:border-infor-blue">
          <FileUp className="mx-auto h-6 w-6 text-slate-400" />
          <span className="mt-2 block text-xs font-medium text-slate-700">
            {file ? file.name : 'Choose demand / example file'}
          </span>
          <span className="mt-0.5 block text-[10px] text-slate-400">.docx, .xlsx, .pdf</span>
          <input
            type="file"
            accept=".docx,.xlsx,.xlsm,.pdf,.txt,.md"
            className="hidden"
            disabled={busy}
            onChange={(event) => setFile(event.target.files?.[0] || null)}
          />
        </label>

        <button
          type="button"
          className="btn-primary w-full justify-center"
          disabled={busy || !file}
          onClick={() => file && onGenerate(file)}
        >
          {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <Sparkles className="h-4 w-4" />}
          Generate template
        </button>

        <p className="text-[10px] text-slate-400">
          A structure XML must be loaded first — generated fields bind to its XPaths.
        </p>

        {canExport ? (
          <button
            type="button"
            className="btn-secondary w-full justify-center"
            disabled={busy}
            onClick={onExportTemplateXml}
          >
            <FileCode2 className="h-4 w-4" />
            Export template XML
          </button>
        ) : null}
      </div>
    </section>
  );
}
