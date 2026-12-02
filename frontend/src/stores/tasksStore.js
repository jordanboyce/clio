import { ref } from 'vue'
import { defineStore } from 'pinia'
import http from '../utils/http'

// What this collection is for: its tasks and the skills they draw on, each
// citing the documents that govern or teach it (api/tasks.py). Kept for the
// current collection; switching collections reloads.
export const useTasksStore = defineStore('tasks', () => {
  const collectionId = ref('')
  const tasks = ref([])
  const skills = ref([])
  const loading = ref(false)
  const error = ref('')

  async function load(collection) {
    if (!collection) return
    if (collection === collectionId.value && !error.value) return
    collectionId.value = collection
    tasks.value = []
    skills.value = []
    loading.value = true
    error.value = ''
    try {
      const { data } = await http.get(`/api/collections/${encodeURIComponent(collection)}/tasks`)
      tasks.value = data.tasks || []
      skills.value = data.skills || []
    } catch (err) {
      error.value = err?.message || 'The tasks could not be read.'
    } finally {
      loading.value = false
    }
  }

  async function createSkill(collection, body) {
    const { data } = await http.post(`/api/collections/${encodeURIComponent(collection)}/skills`, body)
    skills.value = [...skills.value, data].sort((a, b) => a.name.localeCompare(b.name))
    return data
  }

  async function updateSkill(collection, skillId, body) {
    const { data } = await http.put(
      `/api/collections/${encodeURIComponent(collection)}/skills/${skillId}`, body)
    skills.value = skills.value.map(s => (s.id === skillId ? data : s))
      .sort((a, b) => a.name.localeCompare(b.name))
    // Tasks resolve skill names from this list, so they follow the rename.
    tasks.value = tasks.value.map(t => ({
      ...t,
      skills: t.skills?.map(s => (s.id === skillId ? { ...s, name: data.name } : s)),
    }))
    return data
  }

  async function deleteSkill(collection, skillId) {
    await http.delete(`/api/collections/${encodeURIComponent(collection)}/skills/${skillId}`)
    skills.value = skills.value.filter(s => s.id !== skillId)
    tasks.value = tasks.value.map(t => ({ ...t, skills: (t.skills || []).filter(s => s.id !== skillId) }))
  }

  async function createTask(collection, body) {
    const { data } = await http.post(`/api/collections/${encodeURIComponent(collection)}/tasks`, body)
    await loadFresh(collection)
    return data
  }

  async function updateTask(collection, taskId, body) {
    await http.put(`/api/collections/${encodeURIComponent(collection)}/tasks/${taskId}`, body)
    await loadFresh(collection)
  }

  async function deleteTask(collection, taskId) {
    await http.delete(`/api/collections/${encodeURIComponent(collection)}/tasks/${taskId}`)
    tasks.value = tasks.value.filter(t => t.id !== taskId)
  }

  // After a task write the server holds the truth (resolved skills, snapshot
  // filenames), so the whole list is reread — it is small.
  async function loadFresh(collection) {
    const { data } = await http.get(`/api/collections/${encodeURIComponent(collection)}/tasks`)
    tasks.value = data.tasks || []
    skills.value = data.skills || skills.value
  }

  function reset() {
    collectionId.value = ''
    tasks.value = []
    skills.value = []
    error.value = ''
  }

  return {
    collectionId, tasks, skills, loading, error,
    load, createSkill, updateSkill, deleteSkill, createTask, updateTask, deleteTask, reset,
  }
})
