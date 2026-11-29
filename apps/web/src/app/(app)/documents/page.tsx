import type { Metadata } from "next";
import { Suspense } from "react";

import { DocumentLibrary, DocumentLibrarySkeleton } from "@/components/documents/document-library";
import { UploadForm } from "@/components/documents/upload-form";
import { PageHeader } from "@/components/ui/page-header";

export const metadata: Metadata = { title: "Documents" };

export default function DocumentsPage() {
  return (
    <div className="space-y-10">
      <PageHeader
        title="Documents"
        description="Your private library. Each PDF is split into passages per page and embedded with a multilingual model, so you can search and ask in English or German and get answers with page citations."
      />

      <UploadForm />

      {/* Static shell above is prerendered; the library streams in per request. */}
      <Suspense fallback={<DocumentLibrarySkeleton />}>
        <DocumentLibrary />
      </Suspense>
    </div>
  );
}
