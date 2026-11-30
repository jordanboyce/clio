import http from './http'

export async function createShare(collectionId, permission = 'read', expiresDays = null, notifyEmail = null) {
  const response = await http.post(`/api/collections/${collectionId}/share`, {
    permission,
    expires_days: expiresDays,
    notify_email: notifyEmail || undefined,
  })
  return response.data
}

export async function createSharesBulk(collectionId, emails, permission = 'read', expiresDays = null) {
  const response = await http.post(`/api/collections/${collectionId}/shares/bulk`, {
    emails,
    permission,
    expires_days: expiresDays,
  })
  return response.data
}

export async function listShares(collectionId) {
  const response = await http.get(`/api/collections/${collectionId}/shares`)
  return response.data.shares || []
}

// Sharing with a group at the identity provider. The answer also says which
// groups this person's own sign-in lists, and whether the server reads groups.
export async function listGroupShares(collectionId) {
  const response = await http.get(`/api/collections/${collectionId}/groups`)
  return {
    groups: response.data.groups || [],
    yourGroups: response.data.your_groups || [],
    available: response.data.available !== false,
  }
}

export async function shareWithGroup(collectionId, group, permission = 'read') {
  const response = await http.put(`/api/collections/${collectionId}/groups`, { group, permission })
  return response.data
}

export async function unshareGroup(collectionId, group) {
  const response = await http.delete(`/api/collections/${collectionId}/groups`, { params: { group } })
  return response.data
}

export async function acceptShare(shareToken) {
  const response = await http.post(`/api/shares/${shareToken}/accept`)
  return response.data
}

export async function revokeShare(shareId) {
  const response = await http.delete(`/api/shares/${shareId}`)
  return response.data
}
