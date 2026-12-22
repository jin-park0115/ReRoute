import { DRAFT_ORDER } from '../components/common/labels'
import { BackLink, BottomBar, type PageProps } from '../components/common/ui'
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
        <BackLink onClick={() => go('home')}>홈</BackLink>
        <h1>보낼 문구</h1>
        <p className="sub">복사해서 직접 보내 주세요. 앱이 대신 보내지는 않아요.</p>
        {!drafts.length && (
          <div className="py-16 text-center"><b className="text-base">지금은 보낼 문구가 없어요</b><p className="sub">일정이 바뀌면 바로 보낼 수 있게 준비해 드려요.</p></div>
        )}
        {drafts.map((d) => {
          const key = `${d.kind}-${d.text}`
          return <DraftCard key={key} draft={d} v={v} toast={toast} value={edits[key] ?? d.text}
            onChange={(text) => setEdits((e) => ({ ...e, [key]: text }))} />
        })}
      </div>
      <BottomBar page="home" go={go} />
    </>
  )
}
