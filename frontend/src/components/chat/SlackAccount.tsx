import { useEffect, useRef, useState } from 'react'
import { beginSlack, finishSlack, getSlackGroups, type SlackAction, type SlackGroup } from '../../services/api'
import { WaitButton } from '../common/ui'

interface Props {
  connected: boolean
  selecting: boolean
  busy: boolean
  onAction: (action: SlackAction, value?: string) => void
}

/** 방 이름은 함께 있는 사람들의 이름이다. 같은 이름의 방이 여럿일 때만 뒤에 번호를 붙인다 */
export function groupLabels(groups: SlackGroup[]) {
  const names = groups.map(g => g.name.replace(/^mpdm-/, '').replace(/-\d+$/, '').replace(/--/g, ', '))
  return names.map((name, i) => names.indexOf(name) === names.lastIndexOf(name) ? name
    : name + ' (' + (names.slice(0, i).filter(n => n === name).length + 1) + ')')
}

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

  const labels = groupLabels(groups ?? [])
  return (
    <div className="mt-3 text-sm">
      {!connected ? <>
        <p className="font-medium">내가 고른 대화방 한 곳만 읽고, 글은 쓰지 않아요.</p>
        {waiting
          ? <button type="button" className="btn mt-4 w-full" onClick={() => { cancel.current(); setWaiting(false) }}>연결 취소</button>
          : <button type="button" disabled={busy} className="btn-main mt-4 w-full" onClick={connect}>Slack 계정 연결하기</button>}
        <p className="sub mt-2 text-center">{waiting ? '새로 열린 Slack 창에서 연결을 마쳐 주세요.' : '회사 Slack은 관리자 승인이 필요할 수 있어요.'}</p>
        <details className="fold mt-0">
          <summary>권한 자세히</summary>
          <p className="text-sub">Slack이 요청하는 권한은 참여 중인 모든 그룹 대화방에 적용돼요. 고르지 않은 방의 메시지는 저장하거나 살펴보지 않아요. 공개 채널과 1:1 대화는 읽지 않아요.</p>
        </details>
      </> : <>
        {selecting && <>
          <label className="block font-semibold">
            확인할 그룹 대화방
            <select className="field mt-1.5" disabled={busy || !groups?.length}
              value="" onChange={event => onAction('select', event.currentTarget.value)}>
              <option disabled value="">{groups ? groups.length ? '대화방을 골라 주세요' : '참여 중인 대화방이 없어요' : error ? '목록을 불러오지 못했어요' : '불러오는 중…'}</option>
              {groups?.map((group, i) => <option key={group.id} value={group.id}>{labels[i]}</option>)}
            </select>
          </label>
          {groups?.length === 0 && <p className="sub">이 워크스페이스에는 참여 중인 그룹 대화방이 없어요. 다른 곳을 쓰려면 연결을 끊고 다시 연결해 주세요.</p>}
        </>}
        <div className="flex justify-between">
          {selecting ? <button type="button" className="link" disabled={busy || (!groups && !error)}
            onClick={() => setReload(n => n + 1)}>목록 새로고침</button> : <span />}
          <WaitButton className="link text-sub" busy={busy} onClick={() => onAction('disconnect')}>Slack 연결 끊기</WaitButton>
        </div>
      </>}
      {error && <p role="alert" className="mt-2 text-warn">{error}</p>}
    </div>
  )
}
