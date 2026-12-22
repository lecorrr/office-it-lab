import type { IDataObject } from 'n8n-workflow';

export type FieldEntry = { name: string; value: unknown };
export type ChangeEntry = FieldEntry & { change: 'add' | 'remove' | 'replace' };

/** Collects entries into NetHunt's fields. A field given twice gets both values. */
export function toFields(entries: FieldEntry[]): IDataObject {
	const fields: IDataObject = {};
	for (const { name, value } of entries) {
		fields[name] = name in fields ? merge(fields[name], value) : (value as IDataObject);
	}
	return fields;
}

/** Turns the chosen changes into NetHunt's per-field actions. */
export function toFieldActions(entries: ChangeEntry[]): IDataObject {
	const actions: Record<string, IDataObject> = {};
	for (const { name, value, change } of entries) {
		const action = (actions[name] ??= {});
		const kind = change === 'remove' ? 'remove' : 'add';
		if (change === 'replace') action.overwrite = true;
		action[kind] = kind in action ? merge(action[kind], value) : (value as IDataObject);
		if (action.overwrite && 'remove' in action) {
			throw new Error(`Field "${name}" cannot be replaced and have values removed at once`);
		}
	}
	return actions;
}

function merge(current: unknown, added: unknown): IDataObject[] {
	return [current, added].flat() as IDataObject[];
}
