import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import MCPTab from '../MCPTab.vue'
import http from '../../utils/http'
import { useWebMcp } from '../../composables/useWebMcp'

vi.mock('../../utils/http', () => ({ default: { get: vi.fn(), post: vi.fn() } }))

const existingToken = { id: 'existing', name: 'Other device' }

beforeEach(() => {
  vi.resetAllMocks()
  localStorage.clear()
  http.get.mockImplementation(async (path) => ({ data: {
    '/api/collections': { collections: [{ id: 'research & notes', name: 'Research' }] },
    '/api/mcp/config': { enable_mcp: true },
    '/api/mcp/tokens': { tokens: [existingToken] },
  }[path] }))
})

async function openAnythingLLM() {
  const wrapper = mount(MCPTab, { global: { plugins: [createPinia()] } })
  await flushPromises()
  await wrapper.findAll('button').find(button => button.text() === 'AnythingLLM').trigger('click')
  return wrapper
}

function exportedServer(wrapper) {
  return Object.values(JSON.parse(wrapper.get('pre').text()).mcpServers)[0]
}

describe('MCP client setup', () => {
  it('exports AnythingLLM Streamable HTTP configuration with an encoded collection and no invented credential', async () => {
    const wrapper = await openAnythingLLM()
    const server = exportedServer(wrapper)
    expect(server.type).toBe('streamable')
    expect(new URL(server.url).searchParams.get('collection_id')).toBe('research & notes')
    expect(server.headers.Authorization).toContain('Bearer <PASTE_YOUR_TOKEN')
    expect(server.command).toBeUndefined()
    expect(wrapper.text()).toContain('anythingllm_mcp_servers.json')
    expect(wrapper.text()).toContain('storage/plugins')
    wrapper.unmount()
  })

  it('creates a read-only token and never substitutes its secret for another device token', async () => {
    const wrapper = await openAnythingLLM()
    http.post.mockResolvedValue({ data: { id: 'new', token: 'test-only-secret' } })
    http.get.mockResolvedValue({ data: { tokens: [existingToken, { id: 'new', name: 'AnythingLLM' }] } })
    await wrapper.get('#mcp-token-name').setValue('AnythingLLM')
    await wrapper.findAll('button').find(button => button.text() === 'Generate token').trigger('click')
    await flushPromises()
    expect(http.post).toHaveBeenCalledWith('/api/mcp/tokens', {
      name: 'AnythingLLM', collection_scope: [], can_write: false, expires_in_days: 90, allowlist: false,
      can_overwrite_uploads: false,
    })
    expect(exportedServer(wrapper).headers.Authorization).toBe('Bearer test-only-secret')
    await wrapper.get('#mcp-export-token').setValue('existing')
    expect(wrapper.get('pre').text()).not.toContain('test-only-secret')
    expect(exportedServer(wrapper).headers.Authorization).toContain('Bearer <PASTE_YOUR_TOKEN')
    wrapper.unmount()
  })

  it('offers the grant to replace uploads only with writes, and sends it only when ticked', async () => {
    const wrapper = await openAnythingLLM()
    http.post.mockResolvedValue({ data: { id: 'new', token: 'test-only-secret' } })
    http.get.mockResolvedValue({ data: { tokens: [existingToken] } })
    expect(wrapper.find('#mcp-token-overwrite-uploads').exists()).toBe(false)
    const write = wrapper.findAll('input[type="checkbox"]').find(i => i.element.closest('label')?.textContent.includes('Allow adding and updating sources'))
    await write.setValue(true)
    await wrapper.get('#mcp-token-overwrite-uploads').setValue(true)
    await wrapper.get('#mcp-token-name').setValue('Curator')
    await wrapper.findAll('button').find(button => button.text() === 'Generate token').trigger('click')
    await flushPromises()
    expect(http.post).toHaveBeenCalledWith('/api/mcp/tokens', expect.objectContaining({
      name: 'Curator', can_write: true, can_overwrite_uploads: true,
    }))
    // The form resets: the grant is off again for the next token.
    expect(wrapper.find('#mcp-token-overwrite-uploads').exists()).toBe(false)
    wrapper.unmount()
  })

  it('offers only lifetimes within the server maximum and flags older tokens', async () => {
    http.get.mockImplementation(async (path) => ({ data: {
      '/api/collections': { collections: [{ id: 'default', name: 'Default' }] },
      '/api/mcp/config': { enable_mcp: true },
      '/api/mcp/tokens': {
        max_days: 60,
        tokens: [{ id: 'old', name: 'Old laptop', expires_at: null, exceeds_max_lifetime: true }],
      },
    }[path] }))
    const wrapper = await openAnythingLLM()
    const labels = wrapper.get('#mcp-token-expiry').findAll('option').map((o) => o.text())
    expect(labels).toEqual(['30 days', '60 days (longest allowed)'])
    expect(wrapper.text()).toContain('Rotate')
    http.post.mockResolvedValue({ data: { id: 'new', token: 'test-only-secret' } })
    await wrapper.get('#mcp-token-name').setValue('Laptop')
    await wrapper.findAll('button').find(button => button.text() === 'Generate token').trigger('click')
    await flushPromises()
    // The default of 90 days was above the maximum, so the maximum is sent.
    expect(http.post).toHaveBeenCalledWith('/api/mcp/tokens', expect.objectContaining({ expires_in_days: 60 }))
    wrapper.unmount()
  })

  it('offers a token that never expires only when the server has no maximum', async () => {
    const wrapper = await openAnythingLLM()
    const labels = wrapper.get('#mcp-token-expiry').findAll('option').map((o) => o.text())
    expect(labels).toEqual(['30 days', '90 days', '1 year', 'Never'])
    wrapper.unmount()
  })

  it('lists every connection fact on its own with a copy button', async () => {
    const wrapper = await openAnythingLLM()
    const details = wrapper.get('[data-testid="mcp-connection-details"]')
    const labels = details.findAll('dt').map((d) => d.text())
    expect(labels).toEqual(expect.arrayContaining(['Server URL', 'Legacy SSE URL', 'Authorization header', 'Collection id', 'Tool catalog']))
    expect(details.find('[aria-label="Copy Server URL"]').exists()).toBe(true)
    expect(details.text()).toContain('/mcp?collection_id=research%20%26%20notes')
    wrapper.unmount()
  })

  it('hands over just the server entry when asked, and whole files otherwise', async () => {
    const wrapper = await openAnythingLLM()
    expect(JSON.parse(wrapper.get('pre').text())).toHaveProperty('mcpServers')
    await wrapper.get('#mcp-export-entry-only').setValue(true)
    const entry = wrapper.get('pre').text()
    expect(entry.startsWith('"clio-research-notes": {')).toBe(true)
    expect(entry).not.toContain('mcpServers')
    wrapper.unmount()
  })

  it('writes the token as an environment reference, in the client\'s syntax, when asked', async () => {
    const wrapper = await openAnythingLLM()
    await wrapper.findAll('button').find(button => button.text() === 'Cursor').trigger('click')
    await wrapper.get('#mcp-export-credential').setValue('env')
    await wrapper.get('#mcp-export-envvar').setValue('MY_CLIO_TOKEN')
    expect(exportedServer(wrapper).headers.Authorization).toBe('Bearer ${env:MY_CLIO_TOKEN}')
    await wrapper.get('#mcp-export-credential').setValue('none')
    expect(exportedServer(wrapper).headers).toBeUndefined()
    wrapper.unmount()
  })

  it('offers each client\'s documented formats and switches between them', async () => {
    const wrapper = await openAnythingLLM()
    await wrapper.findAll('button').find(button => button.text() === 'Claude Code').trigger('click')
    const tabs = wrapper.get('[data-testid="mcp-export-formats"]').findAll('[role="tab"]')
    expect(tabs.map((t) => t.text())).toEqual(['.mcp.json', 'Command line'])
    await tabs[1].trigger('click')
    expect(wrapper.get('pre').text()).toContain('claude mcp add --transport http')
    expect(wrapper.text()).toContain('terminal')
    // Picking another client goes back to its first format.
    await wrapper.findAll('button').find(button => button.text() === 'Codex').trigger('click')
    expect(wrapper.get('pre').text()).toContain('[mcp_servers.clio-research-notes]')
    wrapper.unmount()
  })

  it('lets the person hide clients they do not use, remembers it in this browser, and never empties the list', async () => {
    const wrapper = await openAnythingLLM()
    const picker = () => wrapper.get('[data-testid="mcp-client-picker"]')
    const shown = () => picker().findAll('button[aria-pressed]').map((b) => b.text())
    expect(shown()).toContain('Codex')
    expect(picker().text()).toContain('Showing all')

    await picker().findAll('button').find((b) => b.text() === 'Choose clients…').trigger('click')
    const chooser = wrapper.get('[data-testid="mcp-choose-clients"]')
    await chooser.get('[aria-label="Show Codex"]').setValue(false)
    expect(shown()).not.toContain('Codex')
    expect(picker().text()).toContain('1 of')
    expect(JSON.parse(localStorage.getItem('clio_mcp_hidden_clients'))).toEqual(['codex'])

    // Hiding the selected client moves the selection to one still shown.
    await chooser.get('[aria-label="Show AnythingLLM"]').setValue(false)
    expect(wrapper.text()).not.toContain('anythingllm_mcp_servers.json')
    expect(picker().find('button[aria-pressed="true"]').text()).toBe('Claude Code')

    // Everything hidden still leaves the generic entry on screen.
    await chooser.findAll('button').find((b) => b.text() === 'Hide all').trigger('click')
    expect(shown()).toEqual(['Any MCP client'])
    expect(wrapper.get('pre').text()).toContain('Endpoint:')
    await chooser.findAll('button').find((b) => b.text() === 'Show all').trigger('click')
    expect(shown().length).toBeGreaterThan(40)
    expect(localStorage.getItem('clio_mcp_hidden_clients')).toBe('[]')
    wrapper.unmount()
  })

  it('starts from the hidden list this browser saved', async () => {
    localStorage.setItem('clio_mcp_hidden_clients', JSON.stringify(['cursor', 'zed', 'not-a-client']))
    const wrapper = await openAnythingLLM()
    const shown = wrapper.get('[data-testid="mcp-client-picker"]').findAll('button[aria-pressed]').map((b) => b.text())
    expect(shown).not.toContain('Cursor')
    expect(shown).not.toContain('Zed')
    expect(shown).toContain('Claude Code')
    expect(wrapper.get('[data-testid="mcp-client-picker"]').text()).toContain('2 of')
    wrapper.unmount()
  })

  it('names the server after the typed name and makes one entry per ticked collection', async () => {
    http.get.mockImplementation(async (path) => ({ data: {
      '/api/collections': { collections: [{ id: 'research', name: 'Research' }, { id: 'runbooks', name: 'Runbooks' }] },
      '/api/mcp/config': { enable_mcp: true },
      '/api/mcp/tokens': { tokens: [existingToken] },
    }[path] }))
    const wrapper = mount(MCPTab, { global: { plugins: [createPinia()] } })
    await flushPromises()
    await wrapper.findAll('button').find(button => button.text() === 'Claude Code').trigger('click')
    await wrapper.get('#mcp-export-name').setValue('kb')
    expect(Object.keys(JSON.parse(wrapper.get('pre').text()).mcpServers)).toEqual(['kb'])
    await wrapper.get('[aria-label="Collection Runbooks"]').setValue(true)
    const servers = JSON.parse(wrapper.get('pre').text()).mcpServers
    expect(Object.keys(servers)).toEqual(['kb-research', 'kb-runbooks'])
    expect(servers['kb-runbooks'].url).toContain('collection_id=runbooks')
    // Nothing ticked: a single unscoped server the agent scopes itself.
    await wrapper.get('[aria-label="Collection Research"]').setValue(false)
    await wrapper.get('[aria-label="Collection Runbooks"]').setValue(false)
    expect(JSON.parse(wrapper.get('pre').text()).mcpServers.kb.url).toMatch(/\/mcp$/)
    wrapper.unmount()
  })
})

describe('OAuth sign-in from the client', () => {
  it('shows the one URL to paste when the deployment names an authorization server', async () => {
    http.get.mockImplementation(async (path) => ({ data: {
      '/api/collections': { collections: [{ id: 'default', name: 'Default' }] },
      '/api/mcp/config': { enable_mcp: true },
      '/api/mcp/tokens': { tokens: [] },
      '/api/mcp/oauth': {
        enabled: true, resource: 'https://clio.agency.test/mcp',
        authorization_server: 'https://sso.agency.test/realms/main', scope: 'clio:mcp',
      },
    }[path] }))
    const wrapper = mount(MCPTab, { global: { plugins: [createPinia()] } })
    await flushPromises()
    const panel = wrapper.get('[data-testid="mcp-oauth"]')
    expect(panel.get('#mcp-oauth-url').text()).toBe('https://clio.agency.test/mcp')
    expect(panel.text()).toContain('sso.agency.test')
    expect(panel.text()).toContain('clio:mcp')
    expect(panel.text()).not.toContain('PASTE_YOUR_TOKEN')
    expect(wrapper.text()).toContain('Claude Desktop, claude.ai, ChatGPT')
    wrapper.unmount()
  })

  it('stays silent when OAuth is not configured, so token setup is the only story', async () => {
    const wrapper = mount(MCPTab, { global: { plugins: [createPinia()] } })
    await flushPromises()
    expect(wrapper.find('[data-testid="mcp-oauth"]').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('Sign in from your client')
    wrapper.unmount()
  })
})

describe('Agents in this browser (WebMCP)', () => {
  beforeEach(() => useWebMcp()._reset())

  it('says this browser has no WebMCP and shows no switch', async () => {
    const wrapper = mount(MCPTab, { global: { plugins: [createPinia()] } })
    await flushPromises()
    const card = wrapper.get('[data-testid="mcp-browser-agents"]')
    expect(card.text()).toContain('does not offer WebMCP')
    expect(card.find('input[type="checkbox"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('lists the read-only tools it offers once the API is there', async () => {
    const context = { registerTool: vi.fn(() => new Promise(() => {})) }
    const client = {
      initialize: vi.fn(async () => ({})),
      listTools: vi.fn(async () => [
        { name: 'search_documents', annotations: { readOnlyHint: true } },
        { name: 'write_document', annotations: { readOnlyHint: false } },
      ]),
      callTool: vi.fn(),
    }
    await useWebMcp().start({ modelContext: context, client, win: { document: {}, navigator: { userAgent: 'Chrome/157.0.0.0' }, isSecureContext: true } })
    const wrapper = mount(MCPTab, { global: { plugins: [createPinia()] } })
    await flushPromises()
    const card = wrapper.get('[data-testid="mcp-browser-agents"]')
    expect(card.text()).toContain('1 read-only tool offered')
    expect(card.get('[data-testid="mcp-browser-agents-tools"]').text()).toBe('search_documents')
    expect(card.find('input[type="checkbox"]').exists()).toBe(true)
    wrapper.unmount()
  })

  it('tests the live MCP endpoint from the Connect tab and shows readiness details', async () => {
    http.get.mockImplementation(async (path) => ({ data: {
      '/api/collections': { collections: [{ id: 'default', name: 'Default' }] },
      '/api/mcp/config': { enable_mcp: true },
      '/api/mcp/tokens': { tokens: [] },
      '/api/mcp/health': {
        ok: true, enabled: true, tools_count: 24, visible_collections: 2,
        ask_available: true, latency_ms: 4,
      },
    }[path] }))
    const wrapper = mount(MCPTab, { global: { plugins: [createPinia()] } })
    await flushPromises()
    await wrapper.get('[data-testid="mcp-test-connection"]').trigger('click')
    await flushPromises()
    const result = wrapper.get('[data-testid="mcp-health-result"]')
    expect(result.text()).toContain('Endpoint ready')
    expect(result.text()).toContain('24 tools')
    expect(result.text()).toContain('2 collections')
    expect(result.text()).toContain('Ask ready')
    wrapper.unmount()
  })
})
