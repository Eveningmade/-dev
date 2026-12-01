import { defineStore } from 'pinia';

export const useAgentStore = defineStore('agent', {
  state: () => ({
    skills: [],
    dryRun: false,
    lastMessageAt: null,
  }),
  getters: {
    quickCommands: (state) =>
      state.skills.map((skill) => skill.examples?.[0]).filter(Boolean).slice(0, 4),
  },
  actions: {
    setSkills(skills) {
      this.skills = Array.isArray(skills) ? skills : [];
    },
    setDryRun(value) {
      this.dryRun = Boolean(value);
    },
    markMessage() {
      this.lastMessageAt = Date.now();
    },
  },
});
