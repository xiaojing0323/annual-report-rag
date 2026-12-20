export interface AppError {
  error?: { code?: string; message?: string; trace_id?: string }
  detail?: string | Array<{ msg?: string; loc?: Array<string | number> }>
}

/** T10 年报问答契约（/api/ask）。 */
export type ReportAskStatus = 'answered' | 'refused'

export interface ReportEvidence {
  source_id: string
  chunk_id: string
  doc_id: string
  company: string
  section: string
  page_start: number
  page_end: number
  unit: string
  quote: string
  score: number
}

export interface ReportRetrievalDetail {
  source_id: string
  chunk_id: string
  text: string
  parent_text: string
  score: number
  top1_score: number
  bm25_rank: number | null
  dense_rank: number | null
  company: string
  doc_id: string
  section: string
  section_hint: string
  page_start: number
  page_end: number
  unit: string
  parent_id: string
}

export interface ReportAskResponse {
  answer: string
  status: ReportAskStatus
  evidence: ReportEvidence[]
  retrieval_details?: ReportRetrievalDetail[]
  confidence: number
  should_refuse: boolean
  refusal_reason: string
  trace_id: string
  prompt_version: string
  llm_model: string
}

export interface ReportSearchChunk {
  chunk_id: string
  text: string
  score: number
  page_start: number
  page_end: number
  section: string
  section_hint: string
  unit: string
  parent_id: string
  parent: Record<string, unknown>
}
