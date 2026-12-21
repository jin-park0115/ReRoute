import { useEffect, useRef, useState } from 'react'
import { beginSlack, finishSlack, getSlackGroups, type SlackAction, type SlackGroup } from '../../services/api'

interface Props {
  connected: boolean
  selecting: boolean
  busy: boolean
  onAction: (action: SlackAction, value?: string) => void
}

const button = 'min-h-11 rounded-xl border border-field px-3 text-sm disabled:opacity-50'

export function SlackAccount({ connected, selecting, busy, onAction }: Props) {
  const [waiting, setWaiting] = useState(false)
  const [groups, setGroups] = useState<SlackGroup[]>()
  const [reload, setReload] = useState(0)
  const [error, setError] = useState('')
  const cancel = useRef<() => void>(() => {})

  useEffect(() => () => cancel.current(), [])
  useEffect(() => {
    setGroups(undefined)
    setError('')
    if (!connected || !selecting) return
    let current = true
    const timer = setTimeout(() => {
      getSlackGroups().then(list => {
        if (current) setGroups(list)
      }).catch(err => {
        if (current) setError(err.message)
      })
    }, 0)
    return () => { current = false; clearTimeout(timer) }
  }, [connected, selecting, reload])

  async function connect() {
    const popup = window.open('about:blank', '_blank', 'popup,width=620,height=760')
    if (!popup) return setError('팝업을 허용한 뒤 다시 연결해 주세요.')
    popup.opener = null
    setWaiting(true)
    setError('')
    let closed = false
    let channel: BroadcastChannel | undefined
    const timer = setTimeout(() => fail('연결 시간이 지났어요. 다시 연결해 주세요.'), 300000)
    function clean() {
      closed = true
      clearTimeout(timer)
      channel?.close()
      popup?.close()
    }
    function fail(message: string) {
      if (closed) return
      clean()
      setWaiting(false)
      setError(message)
    }
    cancel.current = clean
    try {
      const { url } = await beginSlack()
      if (closed) return
      const target = new URL(url)
      const state = target.searchParams.get('state')
      if (target.origin !== 'https://slack.com' || target.pathname !== '/oauth/v2/authorize' || !state) {
        return fail('Slack 연결 주소를 확인해 주세요.')
      }
      channel = new BroadcastChannel('reroute-slack-' + state)
      channel.onmessage = async ({ data }) => {
        if (closed || data?.state !== state || typeof data.code !== 'string') return
        channel?.close()
        try {
          await finishSlack(state, data.code)
          if (closed) return
          clean()
          setWaiting(false)
          onAction('status')
        } catch (err) {
          fail(err instanceof Error ? err.message : 'Slack 연결에 실패했어요.')
        }
      }
      popup.location.replace(url)
    } catch (err) {
      fail(err instanceof Error ? err.message : 'Slack 연결에 실패했어요.')
    }
  }

  return (
    <div className="mt-3 space-y-2 text-sm">
      {!connected ? <>
        <p>Slack 창에서 사용할 워크스페이스와 계정을 선택해 주세요. 관리자 승인이 필요할 수 있어요.</p>
        <p>Slack에 연결하면 내가 참여한 그룹 DM 목록을 불러와요. 감지를 시작한 방의 대화만 일정 판단에 사용해요.</p>
        <p className="sub">Slack 권한은 참여 중인 모든 그룹 DM에 적용돼요. 서버는 감지 대상이 아닌 방의 메시지를 저장하거나 분석하지 않아요.</p>
        <p className="sub">공개 채널과 일대일 DM은 제외해요. Slack에 글을 보내지 않아요.</p>
        {waiting
          ? <button type="button" className={button} onClick={() => { cancel.current(); setWaiting(false) }}>연결 취소</button>
          : <button type="button" disabled={busy} className={button} onClick={connect}>내 Slack 계정 연결</button>}
      </> : <>
        <div className="flex items-center justify-between gap-2">
          <b>내 Slack 계정 연결됨</b>
          <button type="button" className={button} disabled={busy} onClick={() => onAction('disconnect')}>연결 해제</button>
        </div>
        {selecting && <>
          <label className="block">
            기존 그룹 DM 선택
            <select className={button + ' mt-1 block w-full min-w-0 bg-white'} disabled={busy || !groups?.length}
              value="" onChange={event => onAction('select', event.currentTarget.value)}>
              <option disabled value="">{groups ? '감지할 방을 골라 주세요' : error ? '목록 조회 실패' : '목록을 불러오는 중…'}</option>
              {groups?.map(group => <option key={group.id} value={group.id}>
                {group.name.replace(/^mpdm-/, '').replace(/--/g, ', ')} ({group.id})
              </option>)}
            </select>
          </label>
          {groups?.length === 0 && <p>이 워크스페이스에 참여 중인 그룹 DM이 없어요.</p>}
          <button type="button" className={button} disabled={busy || (!groups && !error)}
            onClick={() => setReload(n => n + 1)}>목록 새로고침</button>
          <p className="sub">다른 워크스페이스를 쓰려면 연결을 해제한 뒤 다시 연결해 주세요.</p>
        </>}
      </>}
      {error && <p role="alert" className="text-red-700">{error}</p>}
    </div>
  )
}
