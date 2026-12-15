(function () {
  "use strict";

  function initialize(box) {
    var items = Array.prototype.slice.call(box.querySelectorAll("[data-list-item]"));
    var selectAll = box.querySelector("[data-select-all]");
    var count = box.querySelector("[data-selection-count]");
    var search = box.querySelector("[data-list-search]");

    function update() {
      var selected = items.filter(function (item) {
        return item.checked;
      }).length;
      var visible = items.filter(function (item) {
        return !item.closest(".cb-list-item").hidden;
      });

      if (count) {
        count.textContent = selected + " محدد";
      }
      if (selectAll) {
        var selectedVisible = visible.filter(function (item) {
          return item.checked;
        }).length;
        selectAll.checked = visible.length > 0 && selectedVisible === visible.length;
        selectAll.indeterminate = selectedVisible > 0 && selectedVisible < visible.length;
      }
    }

    items.forEach(function (item) {
      item.addEventListener("change", update);
    });

    if (selectAll) {
      selectAll.addEventListener("change", function () {
        items.forEach(function (item) {
          if (!item.closest(".cb-list-item").hidden) {
            item.checked = selectAll.checked;
          }
        });
        update();
      });
    }

    if (search) {
      search.addEventListener("input", function () {
        var query = search.value.trim().toLocaleLowerCase();
        items.forEach(function (item) {
          var label = item.closest(".cb-list-item");
          label.hidden = query !== "" && !label.textContent.toLocaleLowerCase().includes(query);
        });
        update();
      });
    }

    update();
  }

  document.querySelectorAll("[data-checkbox-list]").forEach(initialize);
})();
