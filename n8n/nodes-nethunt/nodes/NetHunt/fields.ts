import type { IDataObject } from 'n8n-workflow';

export type FieldEntry = { name: string; value: unknown };

/** A field as its folder describes it. */
export type Field = { name: string; valueType: string; multiValue: boolean };

type Wire = string | number | boolean;

/**
 * Turns what was typed into what NetHunt takes. It converts nothing itself: "5" is refused for a
 * number, and a date has to be midnight in UTC, in milliseconds.
 */
export function toWire({ name, valueType }: Field, value: unknown): Wire {
	const text = String(value).trim();
	const refuse = (expected: string) =>
		new Error(`Field "${name}" expects ${expected}, not "${text}"`);
	if (valueType === 'NUMBER') {
		const number = Number(text.replace(/\s/g, '').replace(',', '.'));
		if (text && !Number.isNaN(number)) return number;
		throw refuse('a number');
	}
	if (valueType === 'BOOLEAN') {
		if (/^(true|false)$/i.test(text)) return text.toLowerCase() === 'true';
		throw refuse('true or false');
	}
	if (valueType === 'DATE') {
		const [date] = /^\d{4}-\d{2}-\d{2}(?=$|[T ])/.exec(text) ?? [''];
		const day = new Date(`${date}T00:00:00Z`);
		// JavaScript takes 31 February for 3 March.
		if (date && !Number.isNaN(day.getTime()) && day.toISOString().startsWith(date)) {
			return day.getTime();
		}
		throw refuse('a date such as 2026-12-31');
	}
	if (valueType === 'TIME') {
		const moment = Date.parse(text);
		if (!Number.isNaN(moment)) return moment;
		throw refuse('a date with a time');
	}
	return text;
}

/** An empty value clears the field, so it is left out when there is nothing to clear yet. */
export function toFields(
	entries: FieldEntry[],
	described: Field[],
	{ isNew }: { isNew: boolean },
): IDataObject {
	const fields: IDataObject = {};
	for (const { name, value } of entries) {
		const field = findField(described, name);
		if (value === '' || value === null || value === undefined) {
			if (!isNew) fields[name] ??= null;
			continue;
		}
		const wire = toWire(field, value);
		if (field.multiValue) {
			fields[name] = [...((fields[name] as Wire[] | null) ?? []), wire];
		} else if (fields[name] === undefined || fields[name] === null) {
			fields[name] = wire;
		} else {
			throw new Error(`Field "${name}" holds a single value, and it was given twice`);
		}
	}
	return fields;
}

export function findField(described: Field[], name: string): Field {
	const field = described.find((one) => one.name === name);
	if (!field) throw new Error(`The folder has no field "${name}"`);
	return field;
}
