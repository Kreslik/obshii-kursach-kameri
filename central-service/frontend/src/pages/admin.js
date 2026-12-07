export const admin = {
  title: "Администрирование",
  render() {
    const sections = document.createElement("ul");
    for (const name of ["Пользователи и роли", "Типы заявок"]) {
      const item = document.createElement("li");
      item.textContent = name;
      sections.append(item);
    }
    return sections;
  },
};
