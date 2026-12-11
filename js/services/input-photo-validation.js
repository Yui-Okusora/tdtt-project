/** Production Stage-0 upload validation. No presenter/demo shortcuts. */
export function evaluateUploadPhoto(kind, hasPhoto, validation, loading, expectedPeople = 2) {
  if (!hasPhoto) return { status: "empty", title: "Chưa có ảnh", detail: "Tải ảnh để AI kiểm tra.", instruction: "" };
  if (loading) return { status: "loading", title: "AI đang kiểm tra ảnh…", detail: "Đang kiểm tra nội dung của ảnh vừa tải lên.", instruction: "" };
  if (!validation) return { status: "unchecked", title: "Chưa được AI kiểm tra", detail: "Ảnh chưa có kết quả kiểm tra nội dung.", instruction: "Vui lòng tải lại ảnh hoặc thử lại sau giây lát." };
  if (validation.serviceError) return {
    status: "invalid", title: "AI chưa thể kiểm tra ảnh",
    detail: validation.issues?.[0] || "Hệ thống tạm thời chưa thể kiểm tra ảnh. Vui lòng thử lại sau.",
    instruction: "Vui lòng thử lại sau giây lát hoặc nhấn Thử kiểm tra lại."
  };
  const staleGroup = kind === "group" && validation.validatedPeopleCount !== expectedPeople;
  if (validation.valid !== true || staleGroup) {
    return { status: "invalid", title: "Ảnh chưa hợp lệ", detail: staleGroup ? "Số người đã thay đổi; cần kiểm tra lại ảnh nhóm." : (validation.issues?.[0] || "AI không xác nhận được ảnh này."),
      instruction: kind === "background" ? "Chọn ảnh nền rõ nét, không có người." : `Chụp đủ ${expectedPeople} người, nhìn rõ toàn thân từ đầu đến chân.` };
  }
  return { status: "valid", title: "AI xác nhận ảnh hợp lệ", detail: kind === "background" ? "Nền không có người và phù hợp để tạo ảnh." : `Đủ ${expectedPeople} người và nhìn rõ toàn thân.`, instruction: "" };
}

export function areUploadedPhotosValid({ backgroundPhoto, groupPhoto, validation, uploading, people }) {
  return Boolean(backgroundPhoto && groupPhoto &&
    !uploading?.background && !uploading?.group &&
    validation?.background?.valid === true &&
    validation?.group?.valid === true &&
    validation.group.validatedPeopleCount === people);
}
