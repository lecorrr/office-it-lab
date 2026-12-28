import type {
	IDataObject,
	IExecuteFunctions,
	IHttpRequestMethods,
	IHttpRequestOptions,
	ILoadOptionsFunctions,
	INodePropertyOptions,
	IPollFunctions,
	JsonObject,
} from 'n8n-workflow';
import { NodeApiError } from 'n8n-workflow';

import type { Field } from './fields';

type Context = IExecuteFunctions | ILoadOptionsFunctions | IPollFunctions;

/** n8n itself would wait for as long as the connection stays open. */
const TIMEOUT_MS = 20_000;

/** Fields go by the names that people see, and not by their ids. */
export const BY_NAME = { fieldKeys: 'label' };

export async function netHuntRequest(
	this: Context,
	method: IHttpRequestMethods,
	path: string,
	qs: IDataObject = {},
	body?: IDataObject,
): Promise<IDataObject> {
	const { baseUrl } = await this.getCredentials<{ baseUrl: string }>('netHuntApi');
	const options: IHttpRequestOptions = {
		method,
		url: `${baseUrl.replace(/\/+$/, '')}${path}`,
		qs,
		json: true,
		timeout: TIMEOUT_MS,
		...(body ? { body } : {}),
	};
	try {
		return await this.helpers.httpRequestWithAuthentication.call(this, 'netHuntApi', options);
	} catch (error) {
		throw new NodeApiError(this.getNode(), error as JsonObject);
	}
}

/** Where each kind of list says how to go on, and where it wants to hear it. */
const NEXT = {
	records: { said: 'nextSince', asked: 'since' },
	events: { said: 'nextCursor', asked: 'cursor' },
};

/** Reads a list page after page. A page may be empty and still not be the last. */
export async function netHuntPages(
	this: Context,
	list: keyof typeof NEXT,
	path: string,
	qs: IDataObject,
): Promise<IDataObject[]> {
	const { said, asked } = NEXT[list];
	const found: IDataObject[] = [];
	let page: IDataObject = {};
	do {
		const position = page[said] ? { [asked]: page[said] } : {};
		page = await netHuntRequest.call(this, 'GET', path, { ...qs, ...position });
		found.push(...(page[list] as IDataObject[]));
	} while (page[said]);
	return found;
}

/** An address inside a folder, whatever characters its parts hold. */
export const inFolder = (folderId: string, ...rest: string[]) =>
	['/folders', folderId, ...rest]
		.map((part, at) => (at ? encodeURIComponent(part) : part))
		.join('/');

export async function readFields(this: Context, folderId: string): Promise<Field[]> {
	const folder = await netHuntRequest.call(this, 'GET', inFolder(folderId));
	return folder.fields as unknown as Field[];
}

export async function getFolders(this: ILoadOptionsFunctions): Promise<INodePropertyOptions[]> {
	const folders = (await netHuntRequest.call(this, 'GET', '/folders')) as unknown as IDataObject[];
	return folders.map(({ id, name }) => ({ name: String(name), value: String(id) }));
}

export async function getFields(this: ILoadOptionsFunctions): Promise<INodePropertyOptions[]> {
	const folderId = this.getCurrentNodeParameter('folderId') as string;
	if (!folderId) return [];
	const fields = await readFields.call(this, folderId);
	return fields.map(({ name }) => ({ name, value: name }));
}
