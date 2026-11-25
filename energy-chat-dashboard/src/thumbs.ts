/* Small copies of attached pictures, shown in the sent message. They're
   saved with the conversation (in this browser and in its saved chat), so
   they're kept small: about 20-40 KB each. The model gets the full picture. */

const THUMB_MAX_SIDE = 480;

export function isImageFile(f: File): boolean {
    return f.type.startsWith("image/") || /\.(png|jpe?g|webp|gif|bmp)$/i.test(f.name);
}

async function thumbnail(file: File): Promise<string | null> {
    try {
        // Phone photos are turned upright, as the server does for the model
        const bitmap = await createImageBitmap(file, { imageOrientation: "from-image" });
        const scale = Math.min(1, THUMB_MAX_SIDE / Math.max(bitmap.width, bitmap.height));
        const w = Math.max(1, Math.round(bitmap.width * scale));
        const h = Math.max(1, Math.round(bitmap.height * scale));
        const canvas = document.createElement("canvas");
        canvas.width = w;
        canvas.height = h;
        const ctx = canvas.getContext("2d");
        if (!ctx) return null;
        ctx.fillStyle = "#fff"; // transparent pictures on white, not black
        ctx.fillRect(0, 0, w, h);
        ctx.drawImage(bitmap, 0, 0, w, h);
        bitmap.close();
        return canvas.toDataURL("image/jpeg", 0.82);
    } catch {
        return null; // a picture the browser can't read: shown by name only
    }
}

/* Thumbnails for the pictures among the attachments, in order */
export async function thumbnailsFor(files: File[]): Promise<string[]> {
    const thumbs = await Promise.all(files.filter(isImageFile).map(thumbnail));
    return thumbs.filter((t): t is string => !!t);
}
