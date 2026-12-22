import type {
	IDataObject,
	IExecuteFunctions,
	INodeExecutionData,
	INodeType,
	INodeTypeDescription,
} from 'n8n-workflow';
import { NodeConnectionTypes, NodeOperationError } from 'n8n-workflow';

import { properties } from './description';
import { toFieldActions, toFields, type ChangeEntry, type FieldEntry } from './fields';
import { getFields, getFolders, inPath, netHuntList, netHuntRequest } from './transport';

type Operation = (this: IExecuteFunctions, item: number) => Promise<IDataObject | IDataObject[]>;

const operations: Record<string, Operation> = {
	async 'record:create'(item) {
		const folderId = this.getNodeParameter('folderId', item) as string;
		const entries = this.getNodeParameter('fields.field', item, []) as FieldEntry[];
		return await netHuntRequest.call(
			this,
			'POST',
			`/actions/create-record/${inPath(folderId)}`,
			{},
			{
				timeZone: this.getNodeParameter('timeZone', item) as string,
				fields: toFields(entries),
			},
		);
	},
	async 'record:update'(item) {
		const recordId = this.getNodeParameter('recordId', item) as string;
		const entries = this.getNodeParameter('changes.change', item, []) as ChangeEntry[];
		return await netHuntRequest.call(
			this,
			'POST',
			`/actions/update-record/${inPath(recordId)}`,
			{},
			{
				fieldActions: toFieldActions(entries),
			},
		);
	},
	async 'record:get'(item) {
		const folderId = this.getNodeParameter('folderId', item) as string;
		const recordId = this.getNodeParameter('recordId', item) as string;
		return await netHuntList.call(this, `/searches/find-record/${inPath(folderId)}`, { recordId });
	},
	async 'record:search'(item) {
		const folderId = this.getNodeParameter('folderId', item) as string;
		return await netHuntList.call(this, `/searches/find-record/${inPath(folderId)}`, {
			query: this.getNodeParameter('query', item) as string,
			// NetHunt returns a single record unless it is told how many to look for.
			limit: this.getNodeParameter('limit', item) as number,
		});
	},
	async 'record:delete'(item) {
		const recordId = this.getNodeParameter('recordId', item) as string;
		await netHuntRequest.call(this, 'POST', `/actions/delete-record/${inPath(recordId)}`);
		return { recordId, deleted: true };
	},
	async 'comment:create'(item) {
		const recordId = this.getNodeParameter('recordId', item) as string;
		const text = this.getNodeParameter('text', item) as string;
		return await netHuntRequest.call(
			this,
			'POST',
			`/actions/create-comment/${inPath(recordId)}`,
			{},
			{ text },
		);
	},
	async 'callLog:create'(item) {
		const recordId = this.getNodeParameter('recordId', item) as string;
		const text = this.getNodeParameter('text', item) as string;
		const { time, duration } = this.getNodeParameter('additionalFields', item, {});
		return await netHuntRequest.call(
			this,
			'POST',
			`/actions/create-call-log/${inPath(recordId)}`,
			{},
			{
				text,
				...(time ? { time: new Date(time as string).toISOString() } : {}),
				...(duration === undefined ? {} : { duration }),
			},
		);
	},
	async 'folder:getAll'() {
		return await netHuntList.call(this, '/triggers/readable-folder');
	},
	async 'folder:getFields'(item) {
		const folderId = this.getNodeParameter('folderId', item) as string;
		return await netHuntList.call(this, `/triggers/folder-field/${inPath(folderId)}`);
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
		for (let item = 0; item < this.getInputData().length; item++) {
			try {
				const resource = this.getNodeParameter('resource', item) as string;
				const operation = this.getNodeParameter('operation', item) as string;
				const run = operations[`${resource}:${operation}`];
				if (!run) {
					throw new NodeOperationError(
						this.getNode(),
						`NetHunt has no ${operation} for ${resource}`,
						{
							itemIndex: item,
						},
					);
				}
				const json = await run.call(this, item);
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
