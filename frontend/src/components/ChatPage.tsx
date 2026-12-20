import { useState } from 'react'
import type { AppError, ReportAskResponse, ReportRetrievalDetail } from '../lib/types'

const API_KEY_STORAGE_KEY = 'app_api_key'

interface Turn {
  question: string
  result: ReportAskResponse | null
  error?: string
}

const SAMPLE_QUESTIONS = [
  '宁德时代 2025 年营业收入是多少',
  '宁德时代 2025 合并资产负债表 固定资产',
  '比亚迪2024年营收',
  '今天天气怎么样',
]

export function ChatPage() {
  const [question, setQuestion] = useState('')
  const [turns, setTurns] = useState<Turn[]>([])
  const [loading, setLoading] = useState(false)
  const [apiKey, setApiKey] = useState(() => sessionStorage.getItem(API_KEY_STORAGE_KEY) ?? '')
  const [apiKeyInput, setApiKeyInput] = useState('')
  const [showSettings, setShowSettings] = useState(false)

  function saveApiKey() {
    const value = apiKeyInput.trim()
    if (value) sessionStorage.setItem(API_KEY_STORAGE_KEY, value)
    else sessionStorage.removeItem(API_KEY_STORAGE_KEY)
    setApiKey(value)
    setShowSettings(false)
  }

  function clearApiKey() {
    sessionStorage.removeItem(API_KEY_STORAGE_KEY)
    setApiKey('')
    setApiKeyInput('')
    setShowSettings(false)
  }

  function toggleSettings() {
    setApiKeyInput(apiKey)
    setShowSettings((visible) => !visible)
  }

  async function submit(q: string) {
    const clean = q.trim()
    if (!clean || loading) return
    setQuestion('')
    setLoading(true)
    setTurns((prev) => [...prev, { question: clean, result: null }])
    try {
      const response = await fetch('/api/ask', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'X-API-Key': apiKey,
        },
        body: JSON.stringify({ question: clean }),
      })
      if (!response.ok) {
        if (response.status === 401) {
          let message = '缺少或无效的 X-API-Key，请在设置中填写正确的密钥'
          try {
            const body: AppError = await response.json()
            if (body.error?.message) message = `${body.error.message}，请在设置中重新填写`
          } catch {
            // 响应不是 JSON 时保留默认提示
          }
          throw new Error(message)
        }
        throw new Error(`HTTP ${response.status}`)
      }
      const data: ReportAskResponse = await response.json()
      setTurns((prev) => {
        const next = [...prev]
        next[next.length - 1] = { question: clean, result: data }
        return next
      })
    } catch (err) {
      setTurns((prev) => {
        const next = [...prev]
        next[next.length - 1] = {
          question: clean,
          result: null,
          error: err instanceof Error ? err.message : '请求失败',
        }
        return next
      })
    } finally {
      setLoading(false)
    }
  }

  return (
    <div className="report-app">
      <header className="report-header">
        <div className="report-header-title">
          <h1>A股年报 RAG 知识库问答系统</h1>
          <p>答案带页码、金额有单位、无依据即拒答 · 宁德时代 / 比亚迪</p>
        </div>
        <div className="report-key-area">
          <span className={apiKey ? 'report-key-status is-set' : 'report-key-status'}>
            {apiKey ? 'API 密钥已设置' : '未设置 API 密钥'}
          </span>
          <button type="button" onClick={toggleSettings}>
            {showSettings ? '收起设置' : '设置'}
          </button>
        </div>
      </header>

      {showSettings && (
        <div className="report-settings">
          <label htmlFor="api-key-input">
            X-API-Key（对应后端 APP_API_KEY；留空表示请求不携带密钥）
          </label>
          <div className="report-settings-row">
            <input
              id="api-key-input"
              type="password"
              value={apiKeyInput}
              onChange={(event) => setApiKeyInput(event.target.value)}
              placeholder="输入共享 API-Key"
              autoComplete="off"
            />
            <button type="button" onClick={saveApiKey}>保存</button>
            <button type="button" onClick={clearApiKey}>清除</button>
          </div>
          <p className="report-settings-hint">
            密钥仅保存在当前浏览器会话（sessionStorage），不会写入代码或服务端日志。
          </p>
        </div>
      )}

      <div className="report-thread">
        {turns.length === 0 && (
          <div className="report-welcome">
            <h2>试试这些问题</h2>
            <div className="report-samples">
              {SAMPLE_QUESTIONS.map((sample) => (
                <button key={sample} onClick={() => submit(sample)} disabled={loading}>
                  {sample}
                </button>
              ))}
            </div>
          </div>
        )}
        {turns.map((turn, index) => (
          <section key={index} className="report-turn">
            <div className="report-question">问：{turn.question}</div>
            {turn.error && <div className="report-refused">请求失败：{turn.error}</div>}
            {turn.result && <AnswerBlock result={turn.result} />}
          </section>
        ))}
      </div>

      <form
        className="report-input-bar"
        onSubmit={(event) => {
          event.preventDefault()
          submit(question)
        }}
      >
        <input
          value={question}
          onChange={(event) => setQuestion(event.target.value)}
          placeholder="输入关于年报的问题，例如：宁德时代 2025 年营业收入是多少"
          disabled={loading}
        />
        <button type="submit" disabled={loading || !question.trim()}>
          {loading ? '检索中…' : '提问'}
        </button>
      </form>
    </div>
  )
}

function AnswerBlock({ result }: { result: ReportAskResponse }) {
  const refused = result.should_refuse || result.status === 'refused'
  const [showRetrieval, setShowRetrieval] = useState(false)
  const details = result.retrieval_details ?? []

  return (
    <div className={refused ? 'report-answer report-refused' : 'report-answer'}>
      <div className="report-answer-meta">
        <span className={refused ? 'badge badge-refuse' : 'badge badge-ok'}>
          {refused ? '已拒答' : '已回答'}
        </span>
        <span>置信度 {result.confidence.toFixed(3)}</span>
        {refused && result.refusal_reason && <span>原因：{result.refusal_reason}</span>}
        <span className="report-trace">trace {result.trace_id.slice(0, 8)}</span>
      </div>
      <div className="report-answer-text">{result.answer}</div>
      {result.evidence.length > 0 && (
        <div className="report-evidence">
          <div className="report-evidence-title">引用证据</div>
          {result.evidence.map((item) => (
            <div key={item.source_id} className="report-evidence-item">
              <span className="report-evidence-id">{item.source_id}</span>
              <span>{item.company}</span>
              <span>P{item.page_start}–P{item.page_end}</span>
              {item.unit && <span>单位：{item.unit}</span>}
              <span className="report-evidence-section">{item.section}</span>
              {item.quote && <div className="report-evidence-quote">“{item.quote}”</div>}
            </div>
          ))}
        </div>
      )}
      <div className="report-retrieval">
        <button
          type="button"
          className="report-retrieval-toggle"
          onClick={() => setShowRetrieval((visible) => !visible)}
          aria-expanded={showRetrieval}
        >
          {details.length > 0
            ? (showRetrieval ? '收起召回详情' : `查看召回详情（${details.length}）`)
            : (showRetrieval ? '收起召回说明' : '召回详情（本问题未走向量召回）')}
        </button>
        {showRetrieval && (
          <div className="report-retrieval-panel">
            {details.length > 0 ? (
              <>
                <div className="report-retrieval-note">
                  以下是本次问答实际召回的原文；上方“引用证据”中的 quote 是答案句，不是召回原文。
                </div>
                {details.map((detail) => (
                  <RetrievalItem key={`${detail.source_id}-${detail.chunk_id}`} detail={detail} />
                ))}
              </>
            ) : (
              <div className="report-retrieval-empty">
                该问题未产生向量召回结果（通常由结构化事实库直接回答，或无相关年报证据），因此没有召回原文可展示。
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  )
}

function RetrievalItem({ detail }: { detail: ReportRetrievalDetail }) {
  return (
    <article className="report-retrieval-item">
      <div className="report-retrieval-head">
        <span className="report-evidence-id">{detail.source_id}</span>
        <span>{detail.company}</span>
        <span>P{detail.page_start}–P{detail.page_end}</span>
        <span>RRF {detail.score.toFixed(4)}</span>
        <span>Dense相似度 {detail.top1_score.toFixed(4)}</span>
        {detail.bm25_rank !== null && <span>BM25 #{detail.bm25_rank}</span>}
        {detail.dense_rank !== null && <span>Dense #{detail.dense_rank}</span>}
      </div>
      <div className="report-retrieval-section">{detail.section}</div>
      <div className="report-retrieval-block">
        <div className="report-retrieval-label">命中子块原文（chunk.text）</div>
        <pre>{detail.text || '（空）'}</pre>
      </div>
      <div className="report-retrieval-block">
        <div className="report-retrieval-label">父块原文（喂给模型）</div>
        <pre>{detail.parent_text || '（空）'}</pre>
      </div>
    </article>
  )
}
