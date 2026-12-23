// Engineering Workbench REST client (api/workbench.py).
import { http } from './http'

const enc = encodeURIComponent

export const workbenchApi = {
  projects: (collectionId = 'default') =>
    http.get('/api/workbench/pra/projects', { params: { collection_id: collectionId }, quiet: true }).then(r => r.data),

  entities: (collectionId, projectId, { status = 'all', entityType = '', q = '', limit = 500 } = {}) => {
    const params = { collection_id: collectionId, limit }
    if (status && status !== 'all') params.status = status
    if (entityType) params.entity_type = entityType
    if (q) params.q = q
    return http.get(`/api/workbench/pra/${enc(projectId)}/entities`, { params, quiet: true }).then(r => r.data)
  },

  entityBasis: (collectionId, projectId, nativeId, { entityType = '', includeCandidates = true } = {}) => {
    const params = { collection_id: collectionId, include_candidates: includeCandidates }
    if (entityType) params.entity_type = entityType
    return http
      .get(`/api/workbench/pra/${enc(projectId)}/entities/${enc(nativeId)}/basis`, { params, quiet: true })
      .then(r => r.data)
  },

  proposeBasis: (collectionId, projectId, nativeId, { entityType = '', persistDrafts = true, topK = 8, docTypes = null } = {}) => {
    const params = {}
    if (entityType) params.entity_type = entityType
    return http
      .post(
        `/api/workbench/pra/${enc(projectId)}/entities/${enc(nativeId)}/propose`,
        {
          collection_id: collectionId,
          persist_drafts: persistDrafts,
          top_k: topK,
          doc_types: docTypes,
        },
        { params },
      )
      .then(r => r.data)
  },

  verifyTrace: ({
    collectionId = 'default',
    entityId,
    citationId,
    relationType = 'PARAMETER_BASIS',
    targetState = 'ENGINEER_VERIFIED',
    rationale = '',
    reviewerId = null,
    reviewerRole = 'PRA_ENGINEER',
  }) =>
    http
      .post('/api/workbench/traces/verify', {
        collection_id: collectionId,
        entity_id: entityId,
        citation_id: citationId,
        relation_type: relationType,
        target_state: targetState,
        rationale,
        reviewer_id: reviewerId,
        reviewer_role: reviewerRole,
      })
      .then(r => r.data),

  citation: (collectionId, citationId) =>
    http
      .get(`/api/workbench/citations/${enc(citationId)}`, { params: { collection_id: collectionId }, quiet: true })
      .then(r => r.data),

  verifyAuditChain: (collectionId = 'default') =>
    http
      .get('/api/workbench/audit/verify-chain', { params: { collection_id: collectionId }, quiet: true })
      .then(r => r.data),

  revisionDiff: (collectionId, { fromDocId = '', toDocId = '', docFamilyId = '', fromRev = '', toRev = '' } = {}) => {
    const params = { collection_id: collectionId }
    if (fromDocId) params.from_doc_id = fromDocId
    if (toDocId) params.to_doc_id = toDocId
    if (docFamilyId) params.doc_family_id = docFamilyId
    if (fromRev) params.from_rev = fromRev
    if (toRev) params.to_rev = toRev
    return http.get('/api/workbench/revisions/diff', { params, quiet: true }).then(r => r.data)
  },

  entityBundleUrl: (collectionId, projectId, nativeId, format = 'json') =>
    `/api/workbench/pra/${enc(projectId)}/entities/${enc(nativeId)}/bundle?collection_id=${enc(collectionId)}&format=${enc(format)}`,
}
