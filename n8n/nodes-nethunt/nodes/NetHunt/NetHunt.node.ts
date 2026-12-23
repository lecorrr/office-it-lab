import type {
	IDataObject,
	IExecuteFunctions,
	INodeExecutionData,
	INodeType,
	INodeTypeDescription,
} from 'n8n-workflow';
import { NodeConnectionTypes, NodeOperationError } from 'n8n-workflow';

import { properties } from './description';
import { findField, toFields, toWire, type Field, type FieldEntry } from './fields';
import { BY_NAME, getFields, getFolders, inFolder, netHuntRequest, readFields } from './transport';

/** One item's work. `fields` are read once for all the items of a folder. */
type Task = {
	item: number;
	folderId: string;
	recordId: string;
	fields: () => Promise<Field[]>;
};
type Operation = (this: IExecuteFunctions, task: Task) => Promise<IDataObject | IDataObject[]>;

const operations: Record<string, Operation> = {
	async 'record:create'({ item, folderId, fields }) {
		const entries = this.getNodeParameter('fields.field', item, []) as FieldEntry[];
		const body = { fields: toFields(entries, await fields(), { isNew: true }) };
		return await netHuntRequest.call(this, 'POST', inFolder(folderId, 'records'), BY_NAME, body);
	},
	async 'record:update'({ item, folderId, recordId, fields }) {
		const entries = this.getNodeParameter('fields.field', item, []) as FieldEntry[];
		const body = { fields: toFields(entries, await fields(), { isNew: false }) };
		const path = inFolder(folderId, 'records', recordId);
		return await netHuntRequest.call(this, 'PATCH', path, BY_NAME, body);
	},
	async 'record:get'({ folderId, recordId }) {
		const path = inFolder(folderId, 'records', recordId);
		return await netHuntRequest.call(this, 'GET', path, BY_NAME);
	},
	async 'record:find'({ item, folderId, fields }) {
		const name = this.getNodeParameter('fieldName', item) as string;
		const value = toWire(findField(await fields(), name), this.getNodeParameter('value', item));
		const limit = this.getNodeParameter('limit', item) as number;
		const path = inFolder(folderId, 'records', 'filter');
		const body = { filter: { [name]: { _eq: value } } };
		const { records } = await netHuntRequest.call(this, 'POST', path, { ...BY_NAME, limit }, body);
		return records as IDataObject[];
	},
	async 'record:search'({ item, folderId }) {
		const text = this.getNodeParameter('text', item) as string;
		// Best matches first, and NetHunt gives no more than a hundred.
		const limit = Math.min(this.getNodeParameter('limit', item) as number, 100);
		const path = inFolder(folderId, 'records', 'search');
		const { records } = await netHuntRequest.call(this, 'GET', path, { ...BY_NAME, text, limit });
		return records as IDataObject[];
	},
	async 'record:delete'({ folderId, recordId }) {
		await netHuntRequest.call(this, 'DELETE', inFolder(folderId, 'records', recordId));
		return { id: recordId, deleted: true };
	},
	async 'comment:create'({ item, folderId, recordId }) {
		const text = this.getNodeParameter('text', item) as string;
		const path = inFolder(folderId, 'records', recordId, 'timeline', 'comments');
		return await netHuntRequest.call(this, 'POST', path, {}, { text });
	},
	async 'callLog:create'({ item, folderId, recordId }) {
		const text = this.getNodeParameter('text', item) as string;
		const { time, duration } = this.getNodeParameter('additionalFields', item, {});
		const path = inFolder(folderId, 'records', recordId, 'timeline', 'calls');
		return await netHuntRequest.call(
			this,
			'POST',
			path,
			{},
			{
				text,
				...(time ? { time: new Date(time as string).toISOString() } : {}),
				...(duration === undefined ? {} : { duration: Math.round((duration as number) * 1000) }),
			},
		);
	},
	async 'folder:getAll'() {
		return await netHuntRequest.call(this, 'GET', '/folders');
	},
	async 'folder:getFields'({ fields }) {
		return (await fields()) as unknown as IDataObject[];
	},
};

export class NetHunt implements INodeType {
	description: INodeTypeDescription = {
		displayName: 'NetHunt CRM',
		name: 'netHunt',
		icon: { light: 'file:../../icons/nethunt.svg', dark: 'file:../../icons/nethunt.dark.svg' },
		group: ['output'],
		version: 1,
		subtitle: '={{ $parameter["operation"] + ": " + $parameter["resource"] }}',
		description: 'Work with records, comments and call logs in NetHunt CRM',
		defaults: { name: 'NetHunt CRM' },
		usableAsTool: true,
		inputs: [NodeConnectionTypes.Main],
		outputs: [NodeConnectionTypes.Main],
		credentials: [{ name: 'netHuntApi', required: true }],
		properties,
	};

	methods = { loadOptions: { getFolders, getFields } };

	async execute(this: IExecuteFunctions): Promise<INodeExecutionData[][]> {
		const results: INodeExecutionData[] = [];
		const described = new Map<string, Promise<Field[]>>();
		for (let item = 0; item < this.getInputData().length; item++) {
			try {
				const resource = this.getNodeParameter('resource', item) as string;
				const operation = this.getNodeParameter('operation', item) as string;
				const run = operations[`${resource}:${operation}`];
				if (!run) {
					const text = `NetHunt has no ${operation} for ${resource}`;
					throw new NodeOperationError(this.getNode(), text, { itemIndex: item });
				}
				const folderId = this.getNodeParameter('folderId', item, '') as string;
				const recordId = this.getNodeParameter('recordId', item, '') as string;
				const fields = async () => {
					const known = described.get(folderId) ?? readFields.call(this, folderId);
					described.set(folderId, known);
					return await known;
				};
				const json = await run.call(this, { item, folderId, recordId, fields });
				results.push(
					...this.helpers.constructExecutionMetaData(this.helpers.returnJsonArray(json), {
						itemData: { item },
					}),
				);
			} catch (error) {
				if (!this.continueOnFail()) {
					throw new NodeOperationError(this.getNode(), error as Error, { itemIndex: item });
				}
				results.push({ json: { error: (error as Error).message }, pairedItem: { item } });
			}
		}
		return [results];
	}
}
