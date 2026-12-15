import { DRAFT_ORDER } from '../components/common/labels'
import { BottomBar, type PageProps } from '../components/common/ui'
import { DraftCard } from '../components/messages/DraftCard'

type Edits = Record<string, string>

/** edits는 App이 들고 있어 탭을 옮겨도 남고, 기록을 처음부터 재생하면 비워진다 */
export function MessagesPage({ r, go, toast, edits, setEdits }: PageProps & {
  toast: (t: string) => void
  edits: Edits
  setEdits: (f: (e: Edits) => Edits) => void
}) {
  const v = r.view!
  const drafts = [...(v.offer?.drafts ?? [])].sort((a, b) => DRAFT_ORDER.indexOf(a.kind) - DRAFT_ORDER.indexOf(b.kind))

  return (
    <>
      <div className="fade-in">
        <h1>연락 초안</h1>
        <p className="sub">내용을 편집하고 복사해 직접 보내세요. 앱에서 메시지를 보내지 않아요.</p>
        {!drafts.length && (
          <div className="box"><b>지금 보낼 연락이 없어요</b><p className="sub">일정에 문제가 생기면 바로 쓸 문구를 준비해 드릴게요.</p></div>
        )}
        {drafts.map((d) => {
          const key = `${d.kind}-${d.text}`
          return <DraftCard key={key} draft={d} v={v} toast={toast} value={edits[key] ?? d.text}
            onChange={(text) => setEdits((e) => ({ ...e, [key]: text }))} />
        })}
      </div>
      <BottomBar page="messages" go={go} />
    </>
  )
}
