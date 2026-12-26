// Optional integrations provided by the embedding shell.
declare const Integrity: { invalidateCache(): void } | undefined;
declare const EDSStore: { patch(section: 'revision', value: { branch: string }): void } | undefined;
