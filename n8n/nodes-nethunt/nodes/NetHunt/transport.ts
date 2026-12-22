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

type Context = IExecuteFunctions | ILoadOptionsFunctions | IPollFunctions;

export async function netHuntRequest(
	this: Context,
	method: IHttpRequestMethods,
	path: string,
	qs: IDataObject = {},
	body?: IDataObject,
): Promise<IDataObject | IDataObject[]> {
	const { baseUrl } = await this.getCredentials<{ baseUrl: string }>('netHuntApi');
	const options: IHttpRequestOptions = {
		method,
		url: `${baseUrl.replace(/\/+$/, '')}${path}`,
		qs,
		// NetHunt takes several field names as a repeated parameter.
		arrayFormat: 'repeat',
		json: true,
		...(body ? { body } : {}),
	};
	try {
		return await this.helpers.httpRequestWithAuthentication.call(this, 'netHuntApi', options);
	} catch (error) {
		throw new NodeApiError(this.getNode(), error as JsonObject);
	}
}

export async function netHuntList(
	this: Context,
	path: string,
	qs: IDataObject = {},
): Promise<IDataObject[]> {
	const answer = await netHuntRequest.call(this, 'GET', path, qs);
	return Array.isArray(answer) ? answer : [answer];
}

/** An id as part of an address, whatever characters it holds. */
export const inPath = (id: string) => encodeURIComponent(id);

export async function getFolders(this: ILoadOptionsFunctions): Promise<INodePropertyOptions[]> {
	const folders = await netHuntList.call(this, '/triggers/readable-folder');
	return folders.map(({ id, name }) => ({ name: String(name), value: String(id) }));
}

export async function getFields(this: ILoadOptionsFunctions): Promise<INodePropertyOptions[]> {
	const folderId = this.getCurrentNodeParameter('folderId') as string;
	if (!folderId) return [];
	const fields = await netHuntList.call(this, `/triggers/folder-field/${inPath(folderId)}`);
	return fields.map(({ name }) => ({ name: String(name), value: String(name) }));
}
