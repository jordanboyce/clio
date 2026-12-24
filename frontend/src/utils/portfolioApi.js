// Research Portfolio & .clio-pack v2 REST client (api/research_portfolio.py).
import http from './http'

const enc = encodeURIComponent

export const ACCESS_TIERS = [
  { id: 'PUBLIC_RELEASED', label: 'Public Released', desc: 'Cleared for external public Research Showcase Portal.' },
  { id: 'LAB_INTERNAL', label: 'Lab Internal', desc: 'Includes internal national-lab working reports and lab notes.' },
  { id: 'UTILITY_PARTNER_PROPRIETARY', label: 'Utility Partner Proprietary', desc: 'Includes consortium and utility partner proprietary material.' },
  { id: 'OUO_CUI', label: 'OUO / CUI', desc: 'Official Use Only / Controlled Unclassified Information.' },
  { id: 'EXPORT_CONTROLLED', label: 'Export Controlled', desc: '10 CFR 810 / ITAR / EAR restricted enclave only.' },
]

export const METRIC_CATEGORIES = [
  { id: 'OM_COST_REDUCTION', label: 'O&M Cost Reduction' },
  { id: 'LABOR_HOURS_SAVED', label: 'Labor Hours Saved' },
  { id: 'RISK_REDUCTION', label: 'Risk Reduction' },
  { id: 'REGULATORY_IMPACT', label: 'Regulatory Impact' },
  { id: 'OUTAGE_REDUCTION', label: 'Outage Reduction' },
  { id: 'ROI_PAYBACK', label: 'ROI / Payback' },
  { id: 'RELIABILITY_GAIN', label: 'Reliability Gain' },
  { id: 'OTHER', label: 'Other' },
]

export function tierBadgeClass(tier) {
  switch (tier) {
    case 'PUBLIC_RELEASED': return 'badge-success'
    case 'LAB_INTERNAL': return 'badge-info'
    case 'UTILITY_PARTNER_PROPRIETARY': return 'badge-warning'
    case 'OUO_CUI': return 'badge-error'
    case 'EXPORT_CONTROLLED': return 'badge-error'
    default: return 'badge-ghost'
  }
}

export function trustBadgeMeta(badge) {
  switch (badge) {
    case 'VERIFIED_CLAIM_LOCKED':
      return { label: 'Verified Claim', cls: 'badge-success' }
    case 'GROUNDED_UNVERIFIED':
      return { label: 'Grounded Draft', cls: 'badge-info' }
    case 'STALE_SUPERSEDED':
      return { label: 'Superseded Source', cls: 'badge-warning' }
    case 'NUMERIC_MISMATCH':
      return { label: 'Numeric Mismatch', cls: 'badge-error' }
    default:
      return { label: 'Unverified Synthesis', cls: 'badge-warning' }
  }
}

function filenameFromDisposition(header, fallback) {
  const raw = String(header || '')
  const match = /filename="?([^";]+)"?/i.exec(raw)
  return match ? match[1] : fallback
}

export const portfolioApi = {
  overview: (collectionId) =>
    http.get(`/api/portfolio/${enc(collectionId)}/overview`).then((r) => r.data),

  setTaxonomyPreset: (collectionId, preset = 'lwrs_plant_optimization') =>
    http.put(`/api/portfolio/${enc(collectionId)}/taxonomy`, { preset }).then((r) => r.data),

  upsertMilestone: (collectionId, payload) =>
    http.post(`/api/portfolio/${enc(collectionId)}/milestones`, payload).then((r) => r.data),

  approvePublicSummary: (collectionId, milestoneId, payload = {}) =>
    http.post(`/api/portfolio/${enc(collectionId)}/milestones/${enc(milestoneId)}/approve-public`, payload).then((r) => r.data),

  addDeliverable: (collectionId, milestoneId, payload) =>
    http.post(`/api/portfolio/${enc(collectionId)}/milestones/${enc(milestoneId)}/deliverables`, payload).then((r) => r.data),

  addValueMetric: (collectionId, milestoneId, payload) =>
    http.post(`/api/portfolio/${enc(collectionId)}/milestones/${enc(milestoneId)}/metrics`, payload).then((r) => r.data),

  synthesizeBriefs: (collectionId, milestoneId, targetAccessTier = null) => {
    const params = targetAccessTier ? { target_access_tier: targetAccessTier } : {}
    return http
      .post(`/api/portfolio/${enc(collectionId)}/milestones/${enc(milestoneId)}/briefs/synthesize`, null, { params })
      .then((r) => r.data)
  },

  verifyBrief: (collectionId, briefId, targetState = 'ENGINEER_VERIFIED') =>
    http
      .post(`/api/portfolio/${enc(collectionId)}/briefs/${enc(briefId)}/verify`, { target_state: targetState })
      .then((r) => r.data),

  buildGraph: (collectionId) =>
    http.post(`/api/portfolio/${enc(collectionId)}/graph/build`).then((r) => r.data),

  buildCapabilityMatrix: (collectionId) =>
    http.post(`/api/portfolio/${enc(collectionId)}/capability-matrix/build`).then((r) => r.data),

  setDocumentAccessTier: (collectionId, documentId, accessTier) =>
    http
      .patch(`/api/portfolio/${enc(collectionId)}/documents/${enc(documentId)}/access-tier`, {
        access_tier: accessTier || null,
      })
      .then((r) => r.data),

  packPreview: (collectionId, ceiling = 'PUBLIC_RELEASED') =>
    http
      .get(`/api/portfolio/${enc(collectionId)}/export/pack/preview`, { params: { ceiling } })
      .then((r) => r.data),

  async exportPack(collectionId, payload) {
    const res = await http.post(`/api/portfolio/${enc(collectionId)}/export/pack`, payload, {
      responseType: 'blob',
      timeout: 0,
      validateStatus: () => true,
    })
    if (res.status >= 200 && res.status < 300) {
      const fallback = `${collectionId}-${String(payload.ceiling || 'public').toLowerCase()}-v${payload.bundle_version || '2.0.0'}.clio-pack`
      const filename = filenameFromDisposition(res.headers?.['content-disposition'], fallback)
      return { blob: res.data, filename }
    }
    let detail = null
    try {
      const text = await res.data.text()
      const parsed = JSON.parse(text)
      detail = parsed?.detail || parsed
    } catch {
      detail = { message: `Export failed (HTTP ${res.status})` }
    }
    const err = new Error(
      typeof detail === 'string'
        ? detail
        : (detail?.message || `Export failed (HTTP ${res.status})`),
    )
    err.status = res.status
    err.findings = Array.isArray(detail?.findings) ? detail.findings : []
    throw err
  },
}
