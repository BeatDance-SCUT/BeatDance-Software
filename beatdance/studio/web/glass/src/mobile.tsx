import { createRoot } from 'react-dom/client'
import { Pause, Play } from 'lucide-react'
import { GlassButton, GlassButtonGroup, GlassButtonGroupItem, GlassTabs } from '@/components/liquid-glass'

// The existing controllers own navigation, playback and filter state, including
// changes from history, async readiness and saved preferences.
function install() {
  const cleanups: (() => void)[] = []
  function mount(source: HTMLElement, kind: string, render: () => React.ReactNode) {
    const slot = document.createElement('div')
    slot.className = 'glass-root ' + kind
    if (kind === 'glass-dock') source.closest('.mast')!.after(slot)
    else source.before(slot)
    const root = createRoot(slot)
    const refresh = () => root.render(render())
    const observer = new MutationObserver(refresh)
    observer.observe(source, {
      subtree: true, attributes: true, attributeFilter: ['aria-pressed', 'disabled', 'aria-current']
    })
    source.hidden = true
    refresh()
    cleanups.push(() => {
      observer.disconnect()
      root.unmount()
      slot.remove()
      source.hidden = false
    })
  }

  const nav = document.querySelector<HTMLElement>('.mast nav')
  if (nav) {
    const links = Array.from(nav.querySelectorAll('a'))
    mount(nav, 'glass-dock', () => (
      <nav aria-label="主导航">
        <GlassButtonGroup aria-label="页面切换" size="lg" material="tinted" className="bg-[var(--key)] text-[var(--ink)]">
          {links.map(link => {
            const current = link.hasAttribute('aria-current')
            return (
              <GlassButtonGroupItem key={link.href} asChild aria-label={link.textContent ?? ''}
                className={current ? 'w-17 bg-[var(--lift)] text-[var(--ink)]' : 'w-17 text-[var(--ink-2)]'}>
                <a href={link.getAttribute('href')!} aria-current={current ? 'page' : undefined}>
                  <span aria-hidden="true" className="dock-symbol" />
                </a>
              </GlassButtonGroupItem>
            )
          })}
        </GlassButtonGroup>
      </nav>
    ))
  }

  const sample = document.querySelector<HTMLButtonElement>('#home-audition')
  if (sample) mount(sample, 'glass-play', () => {
    const playing = sample.getAttribute('aria-pressed') === 'true'
    const Icon = playing ? Pause : Play
    return (
      <GlassButton size="lg" material="clear" className="w-12 !px-0" disabled={sample.disabled}
        aria-label={playing ? '暂停示例' : '试听示例'} aria-pressed={playing}
        onClick={() => sample.click()} icon={<Icon fill="currentColor" />} />
    )
  })

  const cue = document.querySelector<HTMLButtonElement>('#motion-cue')
  if (cue) mount(cue, 'glass-cue', () => (
    <GlassButton icon={<Play fill="currentColor" />} onClick={() => cue.click()}>播放动作示意</GlassButton>
  ))

  for (const group of document.querySelectorAll<HTMLElement>('.records-toolbar .segmented, .rhythm-filter-top .segmented')) {
    const buttons = Array.from(group.querySelectorAll('button'))
    const options = buttons.map((button, i) => ({
      value: String(i),
      label: button.dataset.days === 'all' ? '全部' : button.textContent?.replace(/^近 /, ''),
      'aria-label': button.textContent ?? undefined
    }))
    mount(group, 'glass-filter', () => {
      const selected = buttons.findIndex(button => button.getAttribute('aria-pressed') === 'true')
      return <GlassTabs aria-label={group.getAttribute('aria-label')!} options={options}
        value={selected < 0 ? null : String(selected)} onValueChange={value => buttons[Number(value)].click()}
        size={buttons.length > 3 ? 'md' : 'lg'}
        className="w-full justify-between [&_[role=radio]]:flex-1"
        highlightClassName="bg-[var(--lift)]" />
    })
  }
  return () => cleanups.forEach(dispose => dispose())
}

export function attach(query: MediaQueryList) {
  let dispose: (() => void) | undefined
  function syncLayout() {
    dispose?.()
    dispose = query.matches ? install() : undefined
  }
  query.addEventListener('change', syncLayout)
  syncLayout()
}
