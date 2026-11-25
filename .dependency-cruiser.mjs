/** @type {import('dependency-cruiser').IConfiguration} */
export default {
  forbidden: [
    {
      name: 'no-circular-ui-chat-lib',
      severity: 'error',
      comment: 'Gate N4: Prevent circular dependencies inside ui/src/components/chat and ui/src/lib.',
      from: { path: '^ui/src/(components/chat|lib)' },
      to: { circular: true },
    },
    {
      name: 'chatstore-single-state-source',
      severity: 'error',
      comment: 'Gate N4: ui/src/lib must not import UI components or duplicate chat state.',
      from: { path: '^ui/src/lib' },
      to: { path: '^ui/src/components' },
    },
  ],
  options: {
    doNotFollow: {
      path: 'node_modules',
    },
    tsConfig: {
      fileName: 'ui/tsconfig.json',
    },
  },
};
