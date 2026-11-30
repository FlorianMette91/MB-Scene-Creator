// Added for MB Scene Creator (2026): serialize previews and rollback after pending writes.
export class ScenePreview {
    private token: string | null = null;
    private queue: Promise<void> = Promise.resolve();
    private closed = false;

    constructor(private callWS: (message: any) => Promise<any>) {}

    apply(payload: any): Promise<void> {
        if (this.closed) return Promise.resolve();
        const task = this.queue.then(async () => {
            if (!this.token) {
                const result = await this.callWS({type: "mb_scene_creator/preview_begin"});
                this.token = result.token;
            }
            await this.callWS({type: "mb_scene_creator/preview_update", token: this.token, payload});
        });
        this.queue = task.catch(() => {});
        return task;
    }

    end(keep = false): Promise<void> {
        this.closed = true;
        const task = this.queue.then(async () => {
            if (this.token) {
                await this.callWS({type: "mb_scene_creator/preview_end", token: this.token, keep});
                this.token = null;
            }
        });
        this.queue = task.catch(() => {});
        return task;
    }
}
